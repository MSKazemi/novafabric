package novasealbatchsigner_test

import (
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/MSKazemi/novafabric/collector/pkg/novasealbatchsigner"
)

func TestNewFactoryIsTheNovaSealBatchSigner(t *testing.T) {
	f := novasealbatchsigner.NewFactory()
	require.NotNil(t, f)
	assert.Equal(t, "novaseal_batch_signer", f.Type().String())
	assert.NotNil(t, f.CreateDefaultConfig())
}

// The OCB config imports this package. If the import line names any other
// package (the module root, or the internal package another module cannot
// import), the builder's generated code does not compile.
func TestBuilderConfigImportsThisPackage(t *testing.T) {
	cfg := readFile(t, filepath.Join("..", "..", "ocb", "builder-config.yaml"))
	assert.Contains(t, cfg,
		"import: github.com/MSKazemi/novafabric/collector/pkg/novasealbatchsigner")
	assert.NotContains(t, cfg, "collector/internal/",
		"another module cannot import an internal package")
}

// ocbSyncHint ends every drift message below: one command rewrites the OCB
// config and the CI builder pin from go.mod (scripts/ocb_sync.py).
const ocbSyncHint = "run `make ocb-sync` from the repository root to rewrite " +
	"collector/ocb/builder-config.yaml and the builder pin in .github/workflows/collector-ci.yml from collector/go.mod"

// Every upstream component in the OCB config is pinned to the version that
// collector/go.mod requires, so the generated distribution builds against the
// same OpenTelemetry release the collector module is tested with. A Dependabot
// bump of go.mod without the same bump here fails this test; `make ocb-sync`
// is the fix.
func TestBuilderConfigVersionsMatchGoMod(t *testing.T) {
	gomod := readFile(t, filepath.Join("..", "..", "go.mod"))
	cfg := readFile(t, filepath.Join("..", "..", "ocb", "builder-config.yaml"))

	unstable := requiredVersion(t, gomod, "go.opentelemetry.io/collector/otelcol")
	stable := requiredVersion(t, gomod, "go.opentelemetry.io/collector/confmap")

	pins := regexp.MustCompile(`gomod:\s*(go\.opentelemetry\.io/collector/\S+)\s+(v\S+)`).
		FindAllStringSubmatch(cfg, -1)
	require.NotEmpty(t, pins, "no upstream component found in builder-config.yaml")
	for _, p := range pins {
		module, version := p[1], p[2]
		want := unstable
		if strings.HasPrefix(version, "v1.") {
			want = stable
		}
		assert.Equal(t, want, version, "%s in builder-config.yaml; %s", module, ocbSyncHint)
	}

	// The builder CI installs must be the same OTel release: a builder older or
	// newer than the modules it assembles generates code for a different API.
	ci := readFile(t, filepath.Join("..", "..", "..", ".github", "workflows", "collector-ci.yml"))
	builder := regexp.MustCompile(`go install go\.opentelemetry\.io/collector/cmd/builder@(v\S+)`).
		FindAllStringSubmatch(ci, -1)
	require.Len(t, builder, 1, "collector-ci.yml must install the OCB builder exactly once")
	assert.Equal(t, unstable, builder[0][1], "OCB builder version in collector-ci.yml; %s", ocbSyncHint)
}

// The go.mod parser must not report a version for a module that is absent,
// or the version test above would compare against an empty string.
func TestFindRequiredVersionMissingAndIndirect(t *testing.T) {
	_, found := findRequiredVersion("require example.com/a v1.0.0\n", "example.com/b")
	assert.False(t, found)
	v, found := findRequiredVersion("require (\n\texample.com/b v1.2.3 // indirect\n)\n", "example.com/b")
	assert.True(t, found)
	assert.Equal(t, "v1.2.3", v)
}

func readFile(t *testing.T, path string) string {
	t.Helper()
	b, err := os.ReadFile(path)
	require.NoError(t, err)
	return string(b)
}

func requiredVersion(t *testing.T, gomod, module string) string {
	t.Helper()
	v, ok := findRequiredVersion(gomod, module)
	require.True(t, ok, "%s not required in go.mod", module)
	return v
}

func findRequiredVersion(gomod, module string) (string, bool) {
	re := regexp.MustCompile(`(?m)^\s*(?:require\s+)?` + regexp.QuoteMeta(module) + `\s+(v\S+)`)
	m := re.FindStringSubmatch(gomod)
	if m == nil {
		return "", false
	}
	return m[1], true
}
