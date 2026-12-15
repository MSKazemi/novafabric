package forwarder

import (
	"regexp"
	"strings"
)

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

// userinfoInText matches the credentials of any URL quoted inside a message.
var userinfoInText = regexp.MustCompile(`://[^\s"/]*@`)

// scrubURL removes the credentials of rawURL from an error text that may quote
// the URL, one of its list entries or its password.
func scrubURL(text, rawURL string) string {
	if !strings.Contains(rawURL, "@") {
		return text
	}
	secrets := []string{rawURL}
	for _, entry := range strings.Split(rawURL, ",") {
		entry = strings.TrimSpace(entry)
		at := strings.LastIndexByte(entry, '@')
		if at < 0 {
			continue
		}
		userinfo := entry[:at]
		if i := strings.Index(userinfo, "://"); i >= 0 {
			userinfo = userinfo[i+3:]
		}
		secrets = append(secrets, entry, userinfo)
		if _, password, ok := strings.Cut(userinfo, ":"); ok {
			secrets = append(secrets, password)
		}
	}
	for _, s := range secrets {
		if s != "" {
			text = strings.ReplaceAll(text, s, "***")
		}
	}
	return userinfoInText.ReplaceAllString(text, "://***@")
}
