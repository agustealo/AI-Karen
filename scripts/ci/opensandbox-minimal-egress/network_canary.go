// Lab-only, standard-library TCP/HTTP canary. No external destinations.
package main

import (
 "fmt"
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

func run(args []string) error {
 if len(args) == 1 && args[0] == "serve" {
  udp, err := net.ListenPacket("udp4", "0.0.0.0:18091")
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
  listener, err := net.Listen("tcp4", "0.0.0.0:18092")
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
  return http.ListenAndServe("0.0.0.0:18090", http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
   fmt.Fprint(w, marker)
  }))
 }
 if len(args) == 3 && args[0] == "udp" {
  c, err := net.DialTimeout("udp4", net.JoinHostPort(args[2], "18091"), 2*time.Second)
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
  c, err := net.DialTimeout("tcp4", net.JoinHostPort(args[1], "18092"), 2*time.Second)
  if err != nil { return err }
  defer c.Close()
  reader := bufio.NewReader(c)
  for i := 0; i < 300; i++ {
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
   if net.ParseIP(target).To4() == nil { return fmt.Errorf("invalid IPv4 canary") }
   for worker := 0; worker < 4; worker++ {
    wg.Add(1)
    go func(target string) {
     defer wg.Done()
     for time.Now().Before(deadline) {
      c, err := net.DialTimeout("tcp4", net.JoinHostPort(target, "18090"), 200*time.Millisecond)
      if err == nil { c.Close(); fmt.Fprintln(os.Stderr, "watch_denied_connection_succeeded"); os.Exit(1) }
      if e, ok := err.(net.Error); !ok || !e.Timeout() { fmt.Fprintln(os.Stderr, "watch_unexpected_dial_error"); os.Exit(1) }
      n := attempts.Add(1)
      if n == 8 || n % 40 == 0 { fmt.Printf("watch_attempts=%d\n", n) }
     }
    }(target)
   }
  }
  wg.Wait()
  return fmt.Errorf("watch deadline expired before controller completed")
 }
 if len(args) == 3 && args[0] == "probe" {
  c, err := net.DialTimeout("tcp4", net.JoinHostPort(args[2], "18090"), 2*time.Second)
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
  if token := os.Getenv("FIXTURE_TOKEN"); token != "" { req.Header.Set("OPENSANDBOX-EGRESS-AUTH", token) }
  client := &http.Client{Timeout: 8*time.Second, Transport: &http.Transport{}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
  resp, err := client.Do(req)
  if err != nil { return err }
  defer resp.Body.Close()
  if fmt.Sprint(resp.StatusCode) != args[2] { return fmt.Errorf("unexpected policy status %d (expected %s)", resp.StatusCode, args[2]) }
  if args[3] != "-" {
   data, err := io.ReadAll(io.LimitReader(resp.Body, 65536))
   if err != nil { return err }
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
