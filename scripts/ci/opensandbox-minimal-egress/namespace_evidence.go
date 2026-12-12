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

func runNamespaceEvidence(args []string) (bool, error) {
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
