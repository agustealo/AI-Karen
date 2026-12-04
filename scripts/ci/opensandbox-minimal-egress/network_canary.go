// Lab-only, standard-library TCP/HTTP canary. No external destinations.
package main

import (
 "fmt"
 "io"
 "net"
 "net/http"
 "os"
 "strings"
 "time"
)

const marker = "karen-egress-fixture"

func run(args []string) error {
 if len(args) == 1 && args[0] == "serve" {
  return http.ListenAndServe("0.0.0.0:18090", http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
   fmt.Fprint(w, marker)
  }))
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
