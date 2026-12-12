// Linux-only, read-only metadata probe for the disposable candidate inventory.
package main

import (
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"syscall"
)

type fileMetadata struct {
	Path string `json:"path"`
	Mode string `json:"mode"`
	UID uint32 `json:"uid"`
	GID uint32 `json:"gid"`
	FileCapabilityState string `json:"file_capability_state"`
	FileCapabilityHex string `json:"file_capability_hex,omitempty"`
}

func inspectFile(path string) (fileMetadata, error) {
	info, err := os.Lstat(path)
	if err != nil { return fileMetadata{}, err }
	if !info.Mode().IsRegular() { return fileMetadata{}, fmt.Errorf("not a resolved regular file") }
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok { return fileMetadata{}, fmt.Errorf("missing Linux stat metadata") }
	out := fileMetadata{Path:path, Mode:fmt.Sprintf("%04o", st.Mode & 07777), UID:st.Uid, GID:st.Gid}
	buf := make([]byte, 64)
	n, err := syscall.Getxattr(path, "security.capability", buf)
	if errors.Is(err, syscall.ENODATA) {
		out.FileCapabilityState = "absent"
		return out, nil
	}
	if err != nil { return fileMetadata{}, fmt.Errorf("capability read: %w", err) }
	if n <= 0 || n > len(buf) { return fileMetadata{}, fmt.Errorf("unexpected capability attribute size") }
	out.FileCapabilityState = "present"
	out.FileCapabilityHex = hex.EncodeToString(buf[:n])
	return out, nil
}

func main() {
	if len(os.Args) != 2 { fmt.Fprintln(os.Stderr, "expected one resolved file path"); os.Exit(1) }
	result, err := inspectFile(os.Args[1])
	if err == nil { err = json.NewEncoder(os.Stdout).Encode(result) }
	if err != nil { fmt.Fprintln(os.Stderr, err); os.Exit(1) }
}
