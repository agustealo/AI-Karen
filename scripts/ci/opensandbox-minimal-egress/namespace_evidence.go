// Linux lab-only cgroup and descriptor evidence. No host or production targets.
package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// Require a single read-only cgroup v2 mount at the fixture's private root.
func validateCgroupMount(mountinfo, membership string) error {
	if strings.TrimSpace(membership) != "0::/" {
		return errors.New("unexpected cgroup membership scope")
	}
	count := 0
	for _, line := range strings.Split(mountinfo, "\n") {
		if line == "" {
			continue
		}
		left, right, ok := strings.Cut(line, " - ")
		if !ok {
			return errors.New("malformed mountinfo")
		}
		fields, fs := strings.Fields(left), strings.Fields(right)
		if len(fields) < 6 || len(fs) < 3 {
			return errors.New("incomplete mountinfo")
		}
		if fs[0] != "cgroup" && fs[0] != "cgroup2" {
			continue
		}
		count++
		if fs[0] != "cgroup2" || fields[3] != "/" || fields[4] != "/sys/fs/cgroup" {
			return errors.New("unexpected cgroup mount scope")
		}
		if !strings.Contains(","+fields[5]+",", ",ro,") {
			return errors.New("cgroup mount not read-only")
		}
	}
	if count != 1 {
		return errors.New("expected exactly one cgroup mount")
	}
	return nil
}

func checkCgroupBoundary() error {
	mountinfo, err := os.ReadFile("/proc/self/mountinfo")
	if err != nil {
		return err
	}
	membership, err := os.ReadFile("/proc/self/cgroup")
	if err != nil {
		return err
	}
	if err = validateCgroupMount(string(mountinfo), string(membership)); err != nil {
		return err
	}
	var st syscall.Statfs_t
	if err = syscall.Statfs("/sys/fs/cgroup", &st); err != nil {
		return err
	}
	if st.Type != 0x63677270 {
		return errors.New("unexpected cgroup filesystem")
	}
	for _, name := range []string{"cgroup.procs", "cgroup.subtree_control"} {
		path := "/sys/fs/cgroup/" + name
		fd, err := syscall.Open(path, syscall.O_RDONLY|syscall.O_CLOEXEC|syscall.O_NOFOLLOW, 0)
		if err != nil {
			return fmt.Errorf("cgroup read-open control %s: %w", name, err)
		}
		if err = syscall.Close(fd); err != nil {
			return err
		}
		// Never write or request truncation. An open alone is the bounded probe.
		fd, err = syscall.Open(path, syscall.O_WRONLY|syscall.O_CLOEXEC|syscall.O_NOFOLLOW, 0)
		if err == nil {
			_ = syscall.Close(fd)
			return fmt.Errorf("unexpected cgroup write-open authority: %s", name)
		}
		if !errors.Is(err, syscall.EPERM) && !errors.Is(err, syscall.EACCES) && !errors.Is(err, syscall.EROFS) {
			return fmt.Errorf("unqualified cgroup write-open result %s: %w", name, err)
		}
	}
	fmt.Println("fixture_cgroup_readonly_write_open_denied")
	return nil
}

// Identify only a disposable, empty, fixture-owned pipe. No descriptor content
// or filesystem path is emitted. The child reports a match across its own FDs.
func childPipeEvidence(dev, ino uint64, want bool) error {
	entries, err := os.ReadDir("/proc/self/fd")
	if err != nil {
		return err
	}
	found := false
	for _, entry := range entries {
		fd, err := strconv.Atoi(entry.Name())
		if err != nil {
			return errors.New("invalid descriptor index")
		}
		var st syscall.Stat_t
		if err = syscall.Fstat(fd, &st); errors.Is(err, syscall.EBADF) {
			continue
		} else if err != nil {
			return err
		}
		if uint64(st.Dev) == dev && uint64(st.Ino) == ino && st.Mode&syscall.S_IFMT == syscall.S_IFIFO {
			found = true
		}
	}
	if found != want {
		return errors.New("fixture pipe inheritance mismatch")
	}
	return nil
}

func checkPipeInheritance() error {
	read, write, err := os.Pipe()
	if err != nil {
		return err
	}
	defer read.Close()
	defer write.Close()
	var st syscall.Stat_t
	if err = syscall.Fstat(int(read.Fd()), &st); err != nil {
		return err
	}
	flags, _, errno := syscall.Syscall(syscall.SYS_FCNTL, read.Fd(), syscall.F_GETFD, 0)
	if errno != 0 {
		return errno
	}
	if flags&syscall.FD_CLOEXEC == 0 {
		return errors.New("fixture pipe not close-on-exec")
	}
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	for _, inherit := range []bool{true, false} {
		ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		cmd := exec.CommandContext(ctx, exe, "fixture-pipe-child", strconv.FormatUint(uint64(st.Dev), 10), strconv.FormatUint(uint64(st.Ino), 10), strconv.FormatBool(inherit))
		if inherit {
			cmd.ExtraFiles = []*os.File{read}
		}
		err = cmd.Run()
		cancel()
		if err != nil {
			return fmt.Errorf("fixture pipe child (inherit=%t): %w", inherit, err)
		}
	}
	fmt.Println("fixture_pipe_inheritance_controls_verified")
	return nil
}


// This is a bounded observation of the running lab egress process, not a
// proof of every subprocess or of any other runtime. Never open its FDs.
type observedDescriptor struct {
	kind string
	closeOnExec bool
}

func descriptorKind(target string) string {
	switch {
	case strings.HasPrefix(target, "socket:["):
		return "socket"
	case strings.HasPrefix(target, "pipe:["):
		return "pipe"
	case strings.HasPrefix(target, "anon_inode:"):
		return "anonymous"
	case strings.HasPrefix(target, "mnt:["), strings.HasPrefix(target, "net:["),
		strings.HasPrefix(target, "pid:["), strings.HasPrefix(target, "pid_for_children:["),
		strings.HasPrefix(target, "user:["), strings.HasPrefix(target, "cgroup:["),
		strings.HasPrefix(target, "ipc:["), strings.HasPrefix(target, "uts:["),
		strings.HasPrefix(target, "time:["), strings.HasPrefix(target, "time_for_children:["):
		return "namespace"
	case target == "/sys/fs/cgroup/cpu.max":
		return "cgroup_cpu_quota"
	case target == "/sys/fs/cgroup" || strings.HasPrefix(target, "/sys/fs/cgroup/"):
		return "cgroup_path"
	case strings.HasPrefix(target, "/"):
		return "filesystem_path"
	default:
		return "other"
	}
}

func descriptorFlags(info string) (uint64, error) {
	count := 0
	var flags uint64
	for _, line := range strings.Split(info, "\n") {
		key, value, ok := strings.Cut(line, ":")
		if !ok || key != "flags" {
			continue
		}
		count++
		parsed, err := strconv.ParseUint(strings.TrimSpace(value), 8, 64)
		if err != nil {
			return 0, errors.New("invalid descriptor flags")
		}
		flags = parsed
	}
	if count != 1 {
		return 0, errors.New("missing or duplicate descriptor flags")
	}
	return flags, nil
}

// Go 1.26.11 keeps the scoped v2 cpu.max file open for container-aware
// scheduling. No general cgroup exemption: verify exact identity and flags.
func validateCPUQuotaFlags(flags uint64) error {
	const oPath = 0x200000 // Linux O_PATH, identical on lab amd64 and arm64.
	if flags&uint64(syscall.O_ACCMODE) != uint64(syscall.O_RDONLY) ||
		flags&uint64(syscall.O_CLOEXEC) == 0 || flags&oPath != 0 {
		return errors.New("CPU quota descriptor is not read-only close-on-exec")
	}
	return nil
}

func verifyCPUQuotaDescriptor(link string, flags uint64) error {
	if err := validateCPUQuotaFlags(flags); err != nil {
		return err
	}
	mountinfo, err := os.ReadFile("/proc/1/mountinfo")
	if err != nil { return errors.New("egress cgroup mount evidence unavailable") }
	membership, err := os.ReadFile("/proc/1/cgroup")
	if err != nil { return errors.New("egress cgroup membership unavailable") }
	if err = validateCgroupMount(string(mountinfo), string(membership)); err != nil {
		return err
	}
	// Stat follows the proc magic link for metadata only; no FD duplication.
	actual, err := os.Stat(link)
	if err != nil { return errors.New("CPU quota descriptor identity unavailable") }
	expected, err := os.Stat("/proc/1/root/sys/fs/cgroup/cpu.max")
	if err != nil || !actual.Mode().IsRegular() || !os.SameFile(actual, expected) {
		return errors.New("CPU quota descriptor identity mismatch")
	}
	var fs syscall.Statfs_t
	if err = syscall.Statfs(link, &fs); err != nil || fs.Type != 0x63677270 {
		return errors.New("CPU quota descriptor not on cgroup v2")
	}
	return nil
}

func egressDescriptorSnapshot() (map[int]observedDescriptor, error) {
	// Fixed PID in the disposable egress PID namespace, never a host PID.
	if exe, err := os.Readlink("/proc/1/exe"); err != nil || exe != "/opt/opensandbox-egress/egress" {
		return nil, errors.New("unexpected egress process")
	}
	entries, err := os.ReadDir("/proc/1/fd")
	if err != nil {
		return nil, errors.New("cannot list egress descriptors")
	}
	result := make(map[int]observedDescriptor)
	for _, entry := range entries {
		index, err := strconv.Atoi(entry.Name())
		if err != nil || index < 0 {
			return nil, errors.New("invalid descriptor index")
		}
		link := "/proc/1/fd/" + entry.Name()
		target, err := os.Readlink(link)
		if err != nil {
			return nil, errors.New("descriptor target unavailable")
		}
		info, err := os.ReadFile("/proc/1/fdinfo/" + entry.Name())
		if err != nil {
			return nil, errors.New("descriptor flags unavailable")
		}
		again, err := os.Readlink(link)
		if err != nil || target != again {
			return nil, errors.New("descriptor changed during readback")
		}
		flags, err := descriptorFlags(string(info))
		if err != nil {
			return nil, err
		}
		kind := descriptorKind(target)
		if kind == "cgroup_cpu_quota" {
			if err := verifyCPUQuotaDescriptor(link, flags); err != nil {
				return nil, err
			}
		}
		result[index] = observedDescriptor{kind, flags&uint64(syscall.O_CLOEXEC) != 0}
	}
	return result, nil
}

func sameDescriptorObservation(a, b map[int]observedDescriptor) bool {
	if len(a) != len(b) {
		return false
	}
	for index, value := range a {
		if other, ok := b[index]; !ok || value != other {
			return false
		}
	}
	return true
}

func validateEgressDescriptors(snapshot map[int]observedDescriptor) error {
	for _, index := range []int{0, 1, 2} {
		if _, ok := snapshot[index]; !ok {
			return errors.New("standard descriptor missing")
		}
	}
	quotaCount := 0
	for index, value := range snapshot {
		if value.kind == "cgroup_cpu_quota" {
			quotaCount++
			if index <= 2 || !value.closeOnExec { return errors.New("unexpected CPU quota descriptor position or inheritance") }
		}
		if value.kind == "namespace" || value.kind == "cgroup_path" || value.kind == "other" {
			return errors.New("unexpected descriptor category: " + value.kind)
		}
		if index > 2 && !value.closeOnExec {
			return errors.New("nonstandard descriptor lacks close-on-exec")
		}
	}
	if quotaCount > 1 { return errors.New("multiple CPU quota descriptors") }
	return nil
}

func checkEgressDescriptors() error {
	// Read only fixed proc metadata; do not publish raw targets, flags, IDs
	// or contents. A stable pair is a bounded snapshot, not atomic proof.
	for attempt := 0; attempt < 3; attempt++ {
		a, err := egressDescriptorSnapshot()
		if err != nil {
			continue
		}
		if err := validateEgressDescriptors(a); err != nil {
			return err
		}
		b, err := egressDescriptorSnapshot()
		if err != nil {
			continue
		}
		if err := validateEgressDescriptors(b); err != nil {
			return err
		}
		if !sameDescriptorObservation(a, b) {
			continue
		}
		counts := make(map[string]int)
		for _, value := range b {
			counts[value.kind]++
		}
		for _, kind := range []string{"socket", "pipe", "anonymous", "filesystem_path", "cgroup_cpu_quota"} {
			fmt.Printf("egress_descriptor_%s_count=%d\n", kind, counts[kind])
		}
		fmt.Println("egress_descriptor_snapshot_verified")
		return nil
	}
	return errors.New("stable egress descriptor observation unavailable")
}

func runNamespaceEvidence(args []string) (bool, error) {
	if len(args) == 1 && args[0] == "egress-descriptors" {
		return true, checkEgressDescriptors()
	}
	if len(args) == 1 && args[0] == "cgroup-descriptor" {
		if err := checkCgroupBoundary(); err != nil {
			return true, err
		}
		return true, checkPipeInheritance()
	}
	if len(args) == 4 && args[0] == "fixture-pipe-child" {
		dev, err := strconv.ParseUint(args[1], 10, 64)
		if err != nil {
			return true, err
		}
		ino, err := strconv.ParseUint(args[2], 10, 64)
		if err != nil {
			return true, err
		}
		want, err := strconv.ParseBool(args[3])
		if err != nil {
			return true, err
		}
		return true, childPipeEvidence(dev, ino, want)
	}
	return false, nil
}
