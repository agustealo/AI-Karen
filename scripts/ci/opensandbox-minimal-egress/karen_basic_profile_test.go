package main

import "testing"

func TestKarenBasicProfile(t *testing.T) {
	for _, tc := range []struct{ key, value string }{
		{"OPENSANDBOX_EGRESS_TOKEN", ""},
		{"OPENSANDBOX_EGRESS_TOKEN", "short"},
		{"OPENSANDBOX_EGRESS_TOKEN", "                                "},
		{"OPENSANDBOX_EGRESS_TOKEN", "abcdefghijklmnopqrstuvwxyz123456\n"},
		{"OPENSANDBOX_EGRESS_MODE", ""},
		{"OPENSANDBOX_EGRESS_MODE", "dns"},
		{"OPENSANDBOX_EGRESS_MODE", "forward"},
		{"OPENSANDBOX_EGRESS_MODE", "typo"},
		{"OPENSANDBOX_EGRESS_REDIRECT_BACKEND", ""},
		{"OPENSANDBOX_EGRESS_REDIRECT_BACKEND", "auto"},
		{"OPENSANDBOX_EGRESS_REDIRECT_BACKEND", "iptables"},
		{"OPENSANDBOX_EGRESS_REDIRECT_BACKEND", "NFT"},
		{"OPENSANDBOX_EGRESS_REDIRECT_BACKEND", " nft "},
		{"OPENSANDBOX_EGRESS_PROFILE", "fast-sandbox"},
		{"OPENSANDBOX_EGRESS_MITMPROXY_TRANSPARENT", "true"},
		{"OPENSANDBOX_EGRESS_MITMPROXY_TRANSPARENT", "1"},
		{"OPENSANDBOX_EGRESS_EXPERIMENTAL_REVISION_RUNTIME", "true"},
		{"OPENSANDBOX_EGRESS_NAMESERVER_EXEMPT", "192.0.2.53"},
		{"OPENSANDBOX_EGRESS_NAMESERVER_EXEMPT", " "},
		{"OPENSANDBOX_EGRESS_UPSTREAM_PROXY", "unsupported"},
		{"OPENSANDBOX_CREDENTIAL_PROXY_SOCKET", "/tmp/socket"},
		{"OPENSANDBOX_EGRESS_FSB_INTERCEPTION_MODE", "credential-bound"},
	} {
		t.Run(tc.key+"="+tc.value, func(t *testing.T) {
			env := map[string]string{"OPENSANDBOX_EGRESS_MODE": "dns+nft", "OPENSANDBOX_EGRESS_REDIRECT_BACKEND": "nft", "OPENSANDBOX_EGRESS_TOKEN": "abcdefghijklmnopqrstuvwxyz123456"}
			env[tc.key] = tc.value
			if validateKarenBasicProfile(func(key string) string { return env[key] }) == nil {
				t.Fatal("unsafe configuration accepted")
			}
		})
	}
	env := map[string]string{"OPENSANDBOX_EGRESS_MODE": "dns+nft", "OPENSANDBOX_EGRESS_REDIRECT_BACKEND": "nft", "OPENSANDBOX_EGRESS_TOKEN": "abcdefghijklmnopqrstuvwxyz123456",
		"OPENSANDBOX_EGRESS_PROFILE": "sidecar", "OPENSANDBOX_EGRESS_MITMPROXY_TRANSPARENT": "false"}
	if err := validateKarenBasicProfile(func(key string) string { return env[key] }); err != nil {
		t.Fatal(err)
	}
}
