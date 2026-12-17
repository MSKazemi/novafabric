package forwarder

import "strings"

// RedactURL returns a NATS URL (or comma-separated list) that is safe to log.
// Everything between the scheme and the last '@' is replaced, so a password
// containing '@' or ',' cannot leak a tail; for a list with credentials only the
// part after the last '@' survives.
func RedactURL(raw string) string {
	at := strings.LastIndexByte(raw, '@')
	if at < 0 {
		return raw
	}
	scheme := ""
	if i := strings.Index(raw, "://"); i >= 0 && i < at {
		scheme = raw[:i+3]
	}
	return scheme + "***@" + raw[at+1:]
}
