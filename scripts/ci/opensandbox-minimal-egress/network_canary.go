// Lab-only, standard-library TCP/HTTP canary. No external destinations.
package main

import (
 "fmt"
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
  return http.ListenAndServe("0.0.0.0:18090", http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
   fmt.Fprint(w, marker)
  }))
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
  req, err := http.NewRequest(args[1], "http://127.0.0.1:18080/policy", strings.NewReader(args[4]))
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
   if !strings.Contains(string(data), args[3]) { return fmt.Errorf("policy response missing expected field") }
  }
  return nil
 }
 return fmt.Errorf("invalid fixture arguments")
}

func main() {
 if err := run(os.Args[1:]); err != nil { fmt.Fprintln(os.Stderr, err); os.Exit(1) }
}
