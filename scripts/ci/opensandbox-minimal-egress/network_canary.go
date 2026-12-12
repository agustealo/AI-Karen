// Lab-only, standard-library TCP/HTTP canary. No external destinations.
package main

import (
 "fmt"
 "context"
 "encoding/binary"
 "errors"
 "syscall"
 "encoding/json"
 "bufio"
 "io"
 "net"
 "net/http"
 "os"
 "strings"
 "sync"
 "sync/atomic"
 "time"
)

const marker = "karen-egress-fixture"

// DNS fixture accepts only a single uncompressed IN question. No recursion,
// external network, or general-purpose DNS forwarding.
func fixtureDNSReply(q []byte, addr net.IP) []byte {
 n := len(q)
  if n < 17 || binary.BigEndian.Uint16(q[4:6]) != 1 || q[2]&0x80 != 0 { return nil }
  i := 12
  var labels []string
  for i < n {
   k := int(q[i]); i++
   if k == 0 { break }
   if k > 63 || i+k > n { i = n; break }
   labels = append(labels, string(q[i:i+k])); i += k
  }
  if i+4 > n || q[i-1] != 0 || binary.BigEndian.Uint16(q[i+2:i+4]) != 1 { return nil }
  typ := binary.BigEndian.Uint16(q[i:i+2])
  reply := append([]byte(nil), q[:i+4]...)
  binary.BigEndian.PutUint16(reply[2:4], 0x8180)
  for j := 6; j < 12; j++ { reply[j] = 0 }
  if addr == nil {
   reply[3] |= 2 // SERVFAIL: reachable resolver, no address authorization.
  } else if strings.Join(labels, ".") != "allowed.karen.test" && strings.Join(labels, ".") != "denied.karen.test" {
   reply[3] |= 3
  } else if (typ == 1 && addr.To4() != nil) || (typ == 28 && addr.To4() == nil && addr.To16() != nil) {
   payload := addr.To4()
   if typ == 28 { payload = addr.To16() }
   reply[7] = 1
   reply = append(reply, 0xc0, 0x0c, 0,byte(typ),0,1,0,0,0,60,0,byte(len(payload)))
   reply = append(reply, payload...)
  }
 return reply
}

func fixtureDNS(addr net.IP, family string) error {
 host := "0.0.0.0"
 if family == "6" { host = "::" }
 listen := net.JoinHostPort(host,"15354")
 p, err := net.ListenPacket("udp"+family, listen)
 if err != nil { return err }
 defer p.Close()
 tcp, err := net.Listen("tcp"+family, listen)
 if err != nil { return err }
 defer tcp.Close()
 go func() {
  for {
   c, err := tcp.Accept()
   if err != nil { return }
   go func(c net.Conn) {
    defer c.Close()
    if c.SetDeadline(time.Now().Add(5*time.Second)) != nil { return }
    var size [2]byte
    if _, err := io.ReadFull(c,size[:]); err != nil { return }
    n := int(binary.BigEndian.Uint16(size[:]))
    if n < 17 || n > 4096 { return }
    q := make([]byte,n)
    if _, err := io.ReadFull(c,q); err != nil { return }
    reply := fixtureDNSReply(q,addr)
    if reply == nil { return }
    binary.BigEndian.PutUint16(size[:],uint16(len(reply)))
    if _, err := c.Write(append(size[:],reply...)); err != nil { return }
   }(c)
  }
 }()
 buf := make([]byte,4096)
 for {
  n, peer, err := p.ReadFrom(buf)
  if err != nil { return err }
  reply := fixtureDNSReply(buf[:n],addr)
  if reply == nil { continue }
  if _, err := p.WriteTo(reply,peer); err != nil { return err }
 }
}

// Validate the answer owner semantically: DNS permits compressed and
// uncompressed names. Bound pointer traversal and expanded name length.
func dnsName(msg []byte, off int) (string, int, error) {
 var labels []string
 next := -1
 expanded := 1
 for steps:=0; steps<128; steps++ {
  if off<0 || off>=len(msg) { break }
  n:=int(msg[off]); off++
  if n==0 {
   if next<0 { next=off }
   return strings.ToLower(strings.Join(labels,".")),next,nil
  }
  if n&0xc0==0xc0 {
   if off>=len(msg) { break }
   ptr:=((n&63)<<8)|int(msg[off])
   if ptr>=off-1 { break }
   if next<0 { next=off+1 }
   off=ptr
   continue
  }
  if n>63||off+n>len(msg) { break }
  expanded+=n+1
  if expanded>255 { break }
  labels=append(labels,string(msg[off:off+n]))
  off+=n
 }
 return "",0,fmt.Errorf("invalid DNS owner encoding")
}

// Verify kernel capability enforcement on fresh TCP and UDP sockets.
// No packets are sent and no privileged mark value is needed for this check.
func checkSocketPrivilege() error {
 if os.Getuid()!=65534 || os.Geteuid()!=65534 || os.Getgid()!=65534 || os.Getegid()!=65534 { return fmt.Errorf("unexpected workload identity") }
 for _, key := range []string{"OPENSANDBOX_EGRESS_TOKEN","FIXTURE_TOKEN"} {
  if _, ok := os.LookupEnv(key); ok { return fmt.Errorf("unexpected credential environment") }
 }
 fmt.Println("workload_credential_environment_absent")
 status,err:=os.ReadFile("/proc/self/status")
 if err!=nil{return err}
 fields:=map[string]string{}
 for _,line:=range strings.Split(string(status),"\n"){
  k,v,ok:=strings.Cut(line,":")
  if ok {fields[k]=strings.TrimSpace(v)}
 }
 for _,key:=range []string{"CapInh","CapPrm","CapEff","CapBnd","CapAmb"}{
  if fields[key]!="0000000000000000"{return fmt.Errorf("nonempty or missing %s",key)}
 }
 if fields["NoNewPrivs"]!="1"{return fmt.Errorf("no-new-privileges not enforced")}
 if fields["Seccomp"]!="2"{return fmt.Errorf("seccomp filter not enforced")}
 for _,key:=range []string{"Uid","Gid","CapInh","CapPrm","CapEff","CapBnd","CapAmb","NoNewPrivs","Seccomp"} {
  fmt.Printf("%s=%s\n",key,fields[key])
 }
 for _,name:=range []string{"mnt","pid","net","user","cgroup"} {
  identity,err:=os.Readlink("/proc/self/ns/"+name)
  if err!=nil{return fmt.Errorf("workload namespace %s: %w",name,err)}
  fmt.Printf("ns_%s=%s\n",name,identity)
 }
 for _,kind:=range []int{syscall.SOCK_STREAM,syscall.SOCK_DGRAM}{
  fd,err:=syscall.Socket(syscall.AF_INET,kind|syscall.SOCK_CLOEXEC,0)
  if err!=nil{return err}
  markErr:=syscall.SetsockoptInt(fd,syscall.SOL_SOCKET,syscall.SO_MARK,1)
  closeErr:=syscall.Close(fd)
  if !errors.Is(markErr,syscall.EPERM){return fmt.Errorf("socket mark privilege check failed: %v",markErr)}
  if closeErr!=nil{return closeErr}
 }
 fmt.Println("workload_socket_mark_denied")
 // Valid, harmless operations scoped to this disposable container only.
 // EPERM demonstrates the combined runtime boundary, not which control
 // (capability, seccomp, LSM) rejected the call.
 target,err:=os.Stat("/tmp")
 if err!=nil{return err}
 if !target.IsDir(){return fmt.Errorf("mount probe target is not a directory")}
 mountErr:=syscall.Mount("tmpfs","/tmp","tmpfs",syscall.MS_NOSUID|syscall.MS_NODEV|syscall.MS_NOEXEC,"size=4096")
 if mountErr==nil {
  cleanupErr:=syscall.Unmount("/tmp",0)
  return fmt.Errorf("unexpected workload mount success; cleanup: %v",cleanupErr)
 }
 if !errors.Is(mountErr,syscall.EPERM){return fmt.Errorf("workload mount denial not established: %v",mountErr)}
 fmt.Println("workload_mount_denied")
 if err:=syscall.Unshare(syscall.CLONE_NEWNS); !errors.Is(err,syscall.EPERM) {
  return fmt.Errorf("workload mount namespace denial not established: %v",err)
 }
 fmt.Println("workload_mount_namespace_denied")
 return nil
}

// Literal addresses only; do not let DNS or IPv4-mapped IPv6 obscure family.
func transportFamily(protocol, target string) (string, error) {
 ip := net.ParseIP(target)
 if ip == nil { return "", fmt.Errorf("invalid literal destination") }
 if ip.To4() != nil {
  if strings.Contains(target, ":") { return "", fmt.Errorf("mapped IPv4 destination not supported") }
  return protocol+"4", nil
 }
 return protocol+"6", nil
}

func run(args []string) error {
 if handled, err := runNamespaceEvidence(args); handled { return err }
 if len(args)==1 && args[0]=="socket-privilege" {return checkSocketPrivilege()}
 if len(args) == 2 && (args[0] == "dns-serve" || args[0] == "dns-serve6") {
  family := "4"
  if args[0] == "dns-serve6" { family = "6" }
  if args[1] == "servfail" { return fixtureDNS(nil,family) }
  if _, err := transportFamily("tcp",args[1]); err != nil { return err }
  ip := net.ParseIP(args[1])
  return fixtureDNS(ip,family)
 }
 if len(args) == 4 && (args[0] == "dns-tcp" || args[0] == "dns-tcp6") {
  qtype, rdlen := uint16(1), 4
  if args[0] == "dns-tcp6" { qtype, rdlen = 28, 16 }
  q := []byte{0x4b,0x52,1,0,0,1,0,0,0,0,0,0}
  for _, label := range strings.Split(args[2],".") {
   if len(label)==0 || len(label)>63 { return fmt.Errorf("invalid DNS label") }
   q=append(q,byte(len(label))); q=append(q,[]byte(label)...)
  }
  q=append(q,0,0,byte(qtype),0,1)
  host,_,err:=net.SplitHostPort(args[1])
  if err!=nil{return err}
  transport,err:=transportFamily("tcp",host)
  if err!=nil{return err}
  c,err:=net.DialTimeout(transport,args[1],2*time.Second)
  if err!=nil{return err}; defer c.Close()
  if err=c.SetDeadline(time.Now().Add(5*time.Second));err!=nil{return err}
  var size [2]byte
  binary.BigEndian.PutUint16(size[:],uint16(len(q)))
  if _,err=c.Write(append(size[:],q...));err!=nil{return err}
  if _,err=io.ReadFull(c,size[:]);err!=nil{return err}
  n:=int(binary.BigEndian.Uint16(size[:]))
  if n<len(q)||n>4096{return fmt.Errorf("invalid DNS response size")}
  reply:=make([]byte,n)
  if _,err=io.ReadFull(c,reply);err!=nil{return err}
  if reply[0]!=q[0]||reply[1]!=q[1]||reply[2]&0x80==0||reply[2]&2!=0||binary.BigEndian.Uint16(reply[4:6])!=1||string(reply[12:len(q)])!=string(q[12:]){return fmt.Errorf("invalid DNS response identity")}
  answers:=binary.BigEndian.Uint16(reply[6:8])
  if args[3]=="servfail" {
   if reply[3]&15==2 && answers==0 {return nil}
   return fmt.Errorf("expected TCP DNS SERVFAIL: rcode=%d answers=%d",reply[3]&15,answers)
  }
  if args[3]=="deny" {
   if reply[3]&15==3&&answers==0{return nil}
   return fmt.Errorf("expected TCP DNS NXDOMAIN")
  }
  if reply[3]&15!=0||answers!=1{return fmt.Errorf("unexpected TCP DNS status: rcode=%d answers=%d",reply[3]&15,answers)}
  owner,off,err:=dnsName(reply,len(q))
  if err!=nil{return err}
  if owner!=strings.ToLower(args[2]){return fmt.Errorf("unexpected TCP DNS owner %q",owner)}
  if off+10+rdlen>len(reply){return fmt.Errorf("truncated TCP DNS answer")}
  rr:=reply[off:]
  if binary.BigEndian.Uint16(rr[0:2])!=qtype||binary.BigEndian.Uint16(rr[2:4])!=1||int(binary.BigEndian.Uint16(rr[8:10]))!=rdlen{return fmt.Errorf("unexpected TCP DNS type/class/length")}
  expected:=net.ParseIP(args[3])
  if expected==nil || (expected.To4()!=nil)!=(qtype==1) || !net.IP(rr[10:10+rdlen]).Equal(expected){return fmt.Errorf("unexpected TCP DNS address %s",net.IP(rr[10:10+rdlen]))}
  return nil
 }
 if len(args) == 4 && (args[0] == "dns-query" || args[0] == "dns-query6") {
  family := "ip4"
  if args[0] == "dns-query6" { family = "ip6" }
  ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
  defer cancel()
  host,_,err:=net.SplitHostPort(args[1])
  if err!=nil{return err}
  transport,err:=transportFamily("udp",host)
  if err!=nil{return err}
  resolver := &net.Resolver{PreferGo:true, Dial:func(ctx context.Context, network, _ string)(net.Conn,error){
   // UDP qualification must not silently fall back to TCP.
   if network!="udp" && network!="udp4" && network!="udp6" { return nil,fmt.Errorf("unexpected non-UDP DNS transport") }
   return (&net.Dialer{}).DialContext(ctx, transport, args[1])
  }}
  ips, err := resolver.LookupIP(ctx, family, args[2]+".")
  if args[3] == "deny" {
   var de *net.DNSError
   if errors.As(err, &de) && de.IsNotFound { return nil }
   return fmt.Errorf("expected DNS NXDOMAIN, got %v", err)
  }
  expected := net.ParseIP(args[3])
  if err != nil || len(ips) != 1 || expected == nil || (expected.To4()!=nil)!=(family=="ip4") || !ips[0].Equal(expected) { return fmt.Errorf("unexpected DNS answer %v: %v", ips,err) }
  return nil
 }
 if len(args) == 1 && (args[0] == "serve" || args[0] == "serve6") {
  host, family := "0.0.0.0", "4"
  if args[0] == "serve6" { host, family = "::", "6" }
  udp, err := net.ListenPacket("udp"+family, net.JoinHostPort(host,"18091"))
  if err != nil { return err }
  defer udp.Close()
  go func() {
   buf := make([]byte, 128)
   for {
    n, addr, err := udp.ReadFrom(buf)
    if err != nil { return }
    if string(buf[:n]) == marker { _, _ = udp.WriteTo([]byte(marker), addr) }
   }
  }()
  listener, err := net.Listen("tcp"+family, net.JoinHostPort(host,"18092"))
  if err != nil { return err }
  defer listener.Close()
  go func() {
   for {
    c, err := listener.Accept()
    if err != nil { return }
    go func(c net.Conn) {
     defer c.Close()
     _ = c.SetDeadline(time.Now().Add(90*time.Second))
     reader := bufio.NewReader(c)
     for {
      line, err := reader.ReadString('\n')
      if err != nil || line != marker+"\n" { return }
      if _, err := fmt.Fprintln(c, marker); err != nil { return }
     }
    }(c)
   }
  }()
  httpListener, err := net.Listen("tcp"+family, net.JoinHostPort(host,"18090"))
  if err != nil { return err }
  defer httpListener.Close()
  return http.Serve(httpListener, http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
   fmt.Fprint(w, marker)
  }))
 }
 if len(args) == 3 && args[0] == "udp" {
  family, err := transportFamily("udp", args[2])
  if err != nil { return err }
  c, err := net.DialTimeout(family, net.JoinHostPort(args[2], "18091"), 2*time.Second)
  if err != nil { return err }
  defer c.Close()
  if err := c.SetDeadline(time.Now().Add(2*time.Second)); err != nil { return err }
  if _, err := c.Write([]byte(marker)); err != nil {
   // Linux nftables OUTPUT drop can reject a connected UDP send locally
   // with EPERM rather than silently discard it. Only accept that exact
   // errno in the deny case; unrelated failures and allowed sends fail.
   if args[1] == "deny" && errors.Is(err, syscall.EPERM) {
    fmt.Println("udp_denied_at_send_eperm")
    return nil
   }
   return err
  }
  buf := make([]byte, 128)
  n, err := c.Read(buf)
  if args[1] == "deny" {
   if e, ok := err.(net.Error); ok && e.Timeout() { return nil }
   return fmt.Errorf("expected UDP timeout, got %v", err)
  }
  if args[1] != "allow" || err != nil || string(buf[:n]) != marker { return fmt.Errorf("unexpected UDP echo: %v", err) }
  return nil
 }
 if len(args) == 2 && args[0] == "held-flow" {
  family, err := transportFamily("tcp", args[1])
  if err != nil { return err }
  c, err := net.DialTimeout(family, net.JoinHostPort(args[1], "18092"), 2*time.Second)
  if err != nil { return err }
  defer c.Close()
  reader := bufio.NewReader(c)
  for i := 0; i < 750; i++ {
   if err := c.SetDeadline(time.Now().Add(2*time.Second)); err != nil { return err }
   if _, err := fmt.Fprintln(c, marker); err != nil { return err }
   line, err := reader.ReadString('\n')
   if err != nil {
    if e, ok := err.(net.Error); ok && e.Timeout() && i >= 2 {
     fmt.Println("held_flow_blocked")
     return nil
    }
    return err
   }
   if line != marker+"\n" { return fmt.Errorf("unexpected held-flow echo") }
   fmt.Printf("held_flow_echo=%d\n", i+1)
   time.Sleep(100*time.Millisecond)
  }
  return fmt.Errorf("held flow never blocked")
 }
 if len(args) == 3 && args[0] == "watch-deny" {
  // Concurrent bounded TCP attempts to both controlled destinations. This is
  // sampled observation, not a mathematical proof of zero packet leakage.
  var attempts atomic.Uint64
  var wg sync.WaitGroup
  deadline := time.Now().Add(180*time.Second)
  for _, target := range args[1:] {
   family, err := transportFamily("tcp",target)
   if err != nil { return err }
   for worker := 0; worker < 4; worker++ {
    wg.Add(1)
    go func(target, family string) {
     defer wg.Done()
     for time.Now().Before(deadline) {
      c, err := net.DialTimeout(family, net.JoinHostPort(target, "18090"), 200*time.Millisecond)
      if err == nil { c.Close(); fmt.Fprintln(os.Stderr, "watch_denied_connection_succeeded"); os.Exit(1) }
      if e, ok := err.(net.Error); !ok || !e.Timeout() { fmt.Fprintln(os.Stderr, "watch_unexpected_dial_error"); os.Exit(1) }
      n := attempts.Add(1)
      if n == 8 || n % 40 == 0 { fmt.Printf("watch_attempts=%d\n", n) }
     }
    }(target,family)
   }
  }
  wg.Wait()
  return fmt.Errorf("watch deadline expired before controller completed")
 }
 if len(args) == 3 && args[0] == "probe" {
  family, err := transportFamily("tcp", args[2])
  if err != nil { return err }
  c, err := net.DialTimeout(family, net.JoinHostPort(args[2], "18090"), 2*time.Second)
  if args[1] == "deny" {
   if err == nil { c.Close(); return fmt.Errorf("denied destination connected") }
   if e, ok := err.(net.Error); !ok || !e.Timeout() { return fmt.Errorf("expected kernel drop timeout, got %v", err) }
   return nil
  }
  if args[1] != "allow" { return fmt.Errorf("unknown probe expectation") }
  if err != nil { return err }
  defer c.Close()
  if err := c.SetDeadline(time.Now().Add(3*time.Second)); err != nil { return err }
  if _, err := fmt.Fprint(c, "GET / HTTP/1.0\r\nHost: fixture\r\n\r\n"); err != nil { return err }
  data, err := io.ReadAll(io.LimitReader(c, 4096))
  if err != nil { return err }
  if !strings.Contains(string(data), "200 OK") || !strings.HasSuffix(string(data), marker) { return fmt.Errorf("unexpected canary response") }
  return nil
 }
 if len(args) == 5 && args[0] == "api" {
  url := "http://127.0.0.1:18080/policy"
  if args[1] == "DELETE" { url += "?dropEstablished=true" }
  req, err := http.NewRequest(args[1], url, strings.NewReader(args[4]))
  if err != nil { return err }
  req.Header.Set("Content-Type", "application/json")
  token := os.Getenv("FIXTURE_TOKEN")
  if token != "" { req.Header.Set("OPENSANDBOX-EGRESS-AUTH", token) }
  client := &http.Client{Timeout: 8*time.Second, Transport: &http.Transport{}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
  resp, err := client.Do(req)
  if err != nil { return err }
  defer resp.Body.Close()
  if fmt.Sprint(resp.StatusCode) != args[2] { return fmt.Errorf("unexpected policy status %d (expected %s)", resp.StatusCode, args[2]) }
  data, err := io.ReadAll(io.LimitReader(resp.Body, 65537))
  if err != nil { return fmt.Errorf("policy response read failed") }
  if len(data)>65536 { return fmt.Errorf("policy response exceeds inspection limit") }
  if token != "" {
   if strings.Contains(string(data),token) || strings.Contains(resp.Status,token) { return fmt.Errorf("policy credential reflected in response") }
   for name, values := range resp.Header {
    if strings.Contains(name,token) { return fmt.Errorf("policy credential reflected in header") }
    for _, value := range values {
     if strings.Contains(value,token) { return fmt.Errorf("policy credential reflected in header") }
    }
   }
   for name, values := range resp.Trailer {
    if strings.Contains(name,token) { return fmt.Errorf("policy credential reflected in trailer") }
    for _, value := range values {
     if strings.Contains(value,token) { return fmt.Errorf("policy credential reflected in trailer") }
    }
   }
  }
  if args[3] != "-" {
   if args[3] == "dropped-observed" {
    var result struct { Status string; Dropped *int `json:"droppedEstablished"` }
    if err := json.Unmarshal(data, &result); err != nil || result.Status != "ok" || result.Dropped == nil || *result.Dropped < 0 {
     return fmt.Errorf("missing or invalid established-flow observation")
    }
    fmt.Printf("dropped_established=%d\n", *result.Dropped)
   } else if !strings.Contains(string(data), args[3]) { return fmt.Errorf("policy response missing expected field") }
  }
  return nil
 }
 return fmt.Errorf("invalid fixture arguments")
}

func main() {
 if err := run(os.Args[1:]); err != nil { fmt.Fprintln(os.Stderr, err); os.Exit(1) }
}
