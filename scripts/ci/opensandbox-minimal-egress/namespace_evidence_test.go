package main

import (
	"os"
	"testing"
)

func TestCgroupMountScope(t *testing.T) {
	good := "30 20 0:28 / /sys/fs/cgroup ro,nosuid,nodev,noexec - cgroup2 cgroup rw\n"
	for _, tc := range []struct {
		name, mount, member string
		valid               bool
	}{
		{"private ro", good, "0::/\n", true},
		{"wrong membership", good, "0::/other\n", false},
		{"missing", "", "0::/", false},
		{"writable", "30 20 0:28 / /sys/fs/cgroup rw - cgroup2 cgroup rw\n", "0::/", false},
		{"wrong root", "30 20 0:28 /other /sys/fs/cgroup ro - cgroup2 cgroup rw\n", "0::/", false},
		{"duplicate", good + good, "0::/", false},
		{"malformed", good + "broken\n", "0::/", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if got := validateCgroupMount(tc.mount, tc.member) == nil; got != tc.valid {
				t.Fatalf("valid=%t expected %t", got, tc.valid)
			}
		})
	}
}

func TestPipeInheritance(t *testing.T) {
	if err := checkPipeInheritance(); err != nil {
		t.Fatal(err)
	}
}

func TestMain(m *testing.M) {
	if handled, err := runNamespaceEvidence(os.Args[1:]); handled {
		if err != nil {
			os.Exit(1)
		}
		os.Exit(0)
	}
	os.Exit(m.Run())
}
