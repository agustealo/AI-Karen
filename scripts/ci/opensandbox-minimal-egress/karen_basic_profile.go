// Minimal-image qualification guard. Not a production authorization boundary.
package main

import (
	"fmt"
	"strings"
)

func validateKarenBasicProfile(getenv func(string) string) error {
	if getenv("OPENSANDBOX_EGRESS_MODE") != "dns+nft" {
		return fmt.Errorf("explicit dns+nft required")
	}
	if getenv("OPENSANDBOX_EGRESS_REDIRECT_BACKEND") != "nft" {
		return fmt.Errorf("explicit native nft redirect required")
	}
	token := getenv("OPENSANDBOX_EGRESS_TOKEN")
	if len(token) < 32 || strings.TrimSpace(token) != token || strings.ContainsAny(token, "\r\n\t ") {
		return fmt.Errorf("explicit policy token of at least 32 bytes without whitespace required")
	}
	profile := getenv("OPENSANDBOX_EGRESS_PROFILE")
	if profile != "" && profile != "sidecar" {
		return fmt.Errorf("only sidecar profile supported")
	}
	for _, key := range []string{
		"OPENSANDBOX_EGRESS_MITMPROXY_TRANSPARENT",
		"OPENSANDBOX_EGRESS_EXPERIMENTAL_REVISION_RUNTIME",
		"OPENSANDBOX_EGRESS_EXPERIMENTAL_FSB_TLS_ADMISSION",
	} {
		if value := getenv(key); value != "" && value != "false" {
			return fmt.Errorf("unsupported setting: %s", key)
		}
	}
	for _, key := range []string{
		"OPENSANDBOX_EGRESS_NAMESERVER_EXEMPT",
		"OPENSANDBOX_EGRESS_UPSTREAM_PROXY",
		"OPENSANDBOX_EGRESS_UPSTREAM_PROXY_AUTH",
		"OPENSANDBOX_CREDENTIAL_PROXY_SOCKET",
		"OPENSANDBOX_EGRESS_VAULT_DIR",
		"OPENSANDBOX_EGRESS_FSB_INTERCEPTION_MODE",
		"OPENSANDBOX_EGRESS_MITMPROXY_SCRIPT",
		"OPENSANDBOX_EGRESS_MITMPROXY_SSL_INSECURE",
		"OPENSANDBOX_EGRESS_MITMPROXY_PASSTHROUGH_HOSTS",
	} {
		if getenv(key) != "" {
			return fmt.Errorf("unsupported setting: %s", key)
		}
	}
	return nil
}
