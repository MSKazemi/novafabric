package main

import (
	"bytes"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/x509"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"

	otlpcommonpb "go.opentelemetry.io/proto/otlp/common/v1"
	otlplogspb "go.opentelemetry.io/proto/otlp/logs/v1"
	otlpresourcepb "go.opentelemetry.io/proto/otlp/resource/v1"
	"google.golang.org/protobuf/proto"
)

// batchWithKeyID writes an (unverifiable) batch whose signing_key_id is keyID.
func batchWithKeyID(t *testing.T, dir, keyID string) string {
	t.Helper()
	rl := &otlplogspb.ResourceLogs{
		Resource: &otlpresourcepb.Resource{Attributes: []*otlpcommonpb.KeyValue{
			strAttr("service.name", "capture"),
			strAttr("nova.batch.signature", "AAAA"),
			strAttr("nova.batch.signing_key_id", keyID),
		}},
	}
	raw, err := proto.Marshal(rl)
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "forged.pb")
	if err := os.WriteFile(path, raw, 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

func otherKeyPEM(t *testing.T, dir string) string {
	t.Helper()
	pub, _, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	spki, err := x509.MarshalPKIXPublicKey(pub)
	if err != nil {
		t.Fatal(err)
	}
	return writePEM(t, dir, "k.pem", spki)
}

// A key ID taken from the batch used to be printed raw, so a batch could make
// the verifier print a second, forged "OK key_id=…" line on stdout (the exit
// code stayed 1, but a script reading stdout saw OK).
func TestVerifierOutputCannotBeForgedThroughTheKeyID(t *testing.T) {
	dir := t.TempDir()
	for _, keyID := range []string{
		"x\nOK key_id=trusted-key",
		"x\rOK key_id=trusted-key",
		"x error=none",
		"x\x1b[2K",
	} {
		var stdout, stderr bytes.Buffer
		code := run([]string{"--batch", batchWithKeyID(t, dir, keyID), "--pubkey", otherKeyPEM(t, dir), "--key-id", "trusted-key"}, &stdout, &stderr)
		if code != 1 {
			t.Fatalf("key ID %q: exit %d, want 1", keyID, code)
		}
		out := stdout.String()
		if strings.Count(out, "\n") != 1 || !strings.HasSuffix(out, "\n") {
			t.Fatalf("key ID %q: want exactly one line, got %q", keyID, out)
		}
		if strings.ContainsAny(strings.TrimSuffix(out, "\n"), "\r\x1b") {
			t.Fatalf("key ID %q: raw control character on stdout: %q", keyID, out)
		}
		// The key ID field is the Go-quoted value, followed by the real error field.
		if want := "INVALID key_id=" + strconv.Quote(keyID) + " error="; !strings.HasPrefix(out, want) {
			t.Fatalf("key ID %q: want prefix %q, got %q", keyID, want, out)
		}
	}
}

func TestOutputFieldLeavesOrdinaryKeyIDsAlone(t *testing.T) {
	for _, s := range []string{"key-verifier-test", "6f1c2a9e-0b7d-4c55-9e1a-3d2f7b8c9a10", "kms/key:1"} {
		if got := outputField(s); got != s {
			t.Fatalf("outputField(%q) = %q, want it unchanged", s, got)
		}
	}
	// Empty stays empty, as "key_id=" printed before.
	if got := outputField(""); got != "" {
		t.Fatalf("outputField(\"\") = %q", got)
	}
}

func TestOutputReasonKeepsSpacesButQuotesControlCharacters(t *testing.T) {
	plain := "novaseal: signature verification failed"
	if got := outputReason(plain); got != plain {
		t.Fatalf("outputReason(%q) = %q", plain, got)
	}
	if got := outputReason("bad\nOK key_id=x"); got != `"bad\nOK key_id=x"` {
		t.Fatalf("outputReason with a newline = %q", got)
	}
}
