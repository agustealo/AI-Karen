package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestInspectFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "fixture")
	if err := os.WriteFile(path, []byte("fixture"), 0750); err != nil { t.Fatal(err) }
	if err := os.Chmod(path, 0750|os.ModeSetuid|os.ModeSetgid); err != nil { t.Fatal(err) }
	got, err := inspectFile(path)
	if err != nil { t.Fatal(err) }
	if got.Path != path || got.Mode != "6750" || got.UID != uint32(os.Getuid()) || got.GID != uint32(os.Getgid()) || got.FileCapabilityState != "absent" || got.FileCapabilityHex != "" {
		t.Fatalf("unexpected metadata: %+v", got)
	}
	for _, invalid := range []string{path+".missing", filepath.Dir(path)} {
		if _, err := inspectFile(invalid); err == nil { t.Fatalf("accepted invalid path %q", invalid) }
	}
	link := path+".link"
	if err := os.Symlink(path, link); err != nil { t.Fatal(err) }
	if _, err := inspectFile(link); err == nil { t.Fatal("accepted unresolved symlink") }
}
