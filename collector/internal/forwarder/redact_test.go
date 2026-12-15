package forwarder

import (
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

const secret = "s3cr3t-pa55"

func TestRedactURLDropsCredentials(t *testing.T) {
	for in, want := range map[string]string{
		"nats://127.0.0.1:4222":                      "nats://127.0.0.1:4222",
		"tls://nova:" + secret + "@hub:4222":         "tls://***@hub:4222",
		"nova:" + secret + "@hub:4222":               "***@hub:4222",
		"nats://" + secret + "@hub:4222":             "nats://***@hub:4222",
		"nats://nova:ab@" + secret + "@hub:4222":     "nats://***@hub:4222",
		"nats://a:4222,nats://u:" + secret + "@b:42": "nats://***@b:42",
	} {
		assert.Equal(t, want, RedactURL(in), in)
	}
}

// A failed connect must not repeat the URL's credentials, whether the URL is
// merely unreachable or malformed (url.Parse quotes what it could not parse).
func TestConnectErrorHoldsNoCredentials(t *testing.T) {
	for _, url := range []string{
		"nats://nova:" + secret + "@127.0.0.1:1",
		"nova:" + secret + "@127.0.0.1:1",
		"nats://" + secret + "@127.0.0.1:1",
		"nats://nova:" + secret + "@bad host:1",
		"nats://nova:" + secret + "%zz@127.0.0.1:1",
		"nats://nova:" + secret + "@127.0.0.1:notaport",
	} {
		_, err := NewNATSPublisher(NATSConfig{URL: url, Stream: "S"})
		require.Error(t, err, url)
		assert.False(t, strings.Contains(err.Error(), secret), "%s -> %s", url, err)
	}
}
