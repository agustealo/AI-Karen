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

func TestDescriptorFlags(t *testing.T) {
	for _, tc := range []struct {
		name, text string
		want, valid bool
	}{
		{"cloexec", "pos:\t0\nflags:\t02000002\n", true, true},
		{"inheritable", "flags:\t02\n", false, true},
		{"invalid octal", "flags:\t09\n", false, false},
		{"missing", "pos:\t0\n", false, false},
		{"duplicate", "flags:\t02\nflags:\t02000002\n", false, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			got, err := descriptorFlags(tc.text)
			if (err == nil) != tc.valid || (tc.valid && got != tc.want) {
				t.Fatalf("unexpected flags result: %t %v", got, err)
			}
		})
	}
}

func TestDescriptorCategories(t *testing.T) {
	for _, tc := range []struct{ target, want string }{
		{"socket:[123]", "socket"},
		{"pipe:[123]", "pipe"},
		{"anon_inode:[eventpoll]", "anonymous"},
		{"net:[123]", "namespace"},
		{"cgroup:[123]", "namespace"},
		{"pid_for_children:[123]", "namespace"},
		{"/sys/fs/cgroup", "cgroup_path"},
		{"/sys/fs/cgroup/cgroup.procs", "cgroup_path"},
		{"/dev/null", "filesystem_path"},
		{"/sys/fs/cgroup-other", "filesystem_path"},
		{"unknown", "other"},
	} {
		if got := descriptorKind(tc.target); got != tc.want {
			t.Fatalf("category: got %s want %s", got, tc.want)
		}
	}
}

func TestDescriptorSnapshotPolicy(t *testing.T) {
	good := func() map[int]observedDescriptor {
		return map[int]observedDescriptor{0: {"filesystem_path", false}, 1: {"pipe", false}, 2: {"pipe", false}, 3: {"socket", true}}
	}
	if err := validateEgressDescriptors(good()); err != nil { t.Fatal(err) }
	if !sameDescriptorObservation(good(), good()) { t.Fatal("identical observation rejected") }
	for _, tc := range []struct{ name string; change func(map[int]observedDescriptor) }{
		{"missing stdio", func(m map[int]observedDescriptor) { delete(m, 0) }},
		{"inheritable socket", func(m map[int]observedDescriptor) { m[3] = observedDescriptor{"socket", false} }},
		{"namespace", func(m map[int]observedDescriptor) { m[3] = observedDescriptor{"namespace", true} }},
		{"cgroup path", func(m map[int]observedDescriptor) { m[3] = observedDescriptor{"cgroup_path", true} }},
		{"unknown", func(m map[int]observedDescriptor) { m[3] = observedDescriptor{"other", true} }},
	} {
		t.Run(tc.name, func(t *testing.T) {
			m := good()
			tc.change(m)
			if validateEgressDescriptors(m) == nil { t.Fatal("invalid snapshot accepted") }
			if sameDescriptorObservation(good(), m) { t.Fatal("changed observation accepted") }
		})
	}
}
