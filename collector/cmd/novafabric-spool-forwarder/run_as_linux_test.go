package main

import (
	"bufio"
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func TestParseRunAs(t *testing.T) {
	id, err := parseRunAs("2001:2001,27,4294967294")
	require.NoError(t, err)
	assert.Equal(t, identity{uid: 2001, groups: []int{2001, 27, 4294967294}}, id)

	for _, s := range []string{
		"2001", "2001:", ":2001", "0:0", "0:2001", "alice:alice", "-1:-1", "2001:2001,", "2001:2001:1",
		"4294967295:1", "1:4294967295", "4294967296:1", " 1:1",
	} {
		_, err := parseRunAs(s)
		assert.Error(t, err, "%q", s)
	}
}

// Nothing in the spool is touched until the forwarder is the user it was told to be.
func TestRunAsThatCannotBeDoneLeavesTheSpoolAlone(t *testing.T) {
	dir := t.TempDir()
	var out bytes.Buffer
	assert.Equal(t, exitUsage, run(append(drainArgs(dir), "--run-as", "nobody"), &out))
	if os.Geteuid() != 0 {
		assert.Equal(t, exitFailure, run(append(drainArgs(dir), "--run-as", "2001:2001"), &out))
	}
	entries, err := os.ReadDir(dir)
	require.NoError(t, err)
	assert.Empty(t, entries)
}

const runAsHelperEnv = "NF_TEST_RUN_AS"

// TestRunAsHelper is not a test of its own: TestTheUserCannotLookIntoTheForwarder starts it,
// once to become the user and wait, once as the user's other process that looks into it.
func TestRunAsHelper(t *testing.T) {
	mode, arg, _ := strings.Cut(os.Getenv(runAsHelperEnv), " ")
	switch mode {
	case "become":
		if err := become(identity{uid: 2001, groups: []int{2001, 2002}}); err != nil {
			fmt.Println("failed:", err)
			os.Exit(1)
		}
		if arg == "hoard" { // take memory until the limit ends the process
			for kept := [][]byte{}; ; kept = append(kept, bytes.Repeat([]byte{1}, 1<<20)) {
				switch len(kept) {
				case 64:
					fmt.Println("took 64 MiB")
				case 1024:
					fmt.Println("took 1 GiB")
					os.Exit(0)
				}
			}
		}
		groups, _ := os.Getgroups()
		fmt.Println("ready", os.Getuid(), os.Geteuid(), os.Getgid(), groups)
		_, _ = os.Stdin.Read(make([]byte, 1))
		os.Exit(0)
	case "look":
		for _, name := range []string{"environ", "mem", "maps", "fd/0"} {
			f, err := os.Open(filepath.Join("/proc", arg, name))
			if err == nil {
				_ = f.Close()
			}
			fmt.Println(name, os.IsPermission(err))
		}
		os.Exit(0)
	default:
		t.Skip("run by TestTheUserCannotLookIntoTheForwarder")
	}
}

// copyForAnyUser copies a program to where every user can run it: "go test" builds the test
// binary in a directory of mode 0700, and t.TempDir is in one too.
func copyForAnyUser(t *testing.T, program string) string {
	t.Helper()
	dir, err := os.MkdirTemp("", "nf-run-as-")
	require.NoError(t, err)
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	require.NoError(t, os.Chmod(dir, 0o755))
	content, err := os.ReadFile(program)
	require.NoError(t, err)
	path := filepath.Join(dir, "helper")
	require.NoError(t, os.WriteFile(path, content, 0o755))
	require.NoError(t, os.Chmod(path, 0o755)) // whatever the umask is
	return path
}

func TestTheUserCannotLookIntoTheForwarder(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("needs root; deploy/hpc/slurm-testbed/epilog-drain.sh checks the same on a cluster")
	}
	helper := func(what string) *exec.Cmd {
		cmd := exec.Command(os.Args[0], "-test.run=^TestRunAsHelper$")
		cmd.Env = []string{runAsHelperEnv + "=" + what, "NOVA_NATS_URL=tls://nova:s3cretpw@127.0.0.1:1"}
		return cmd
	}
	forwarder := helper("become")
	stdin, err := forwarder.StdinPipe()
	require.NoError(t, err)
	stdout, err := forwarder.StdoutPipe()
	require.NoError(t, err)
	require.NoError(t, forwarder.Start())
	defer func() { _ = stdin.Close(); _ = forwarder.Wait() }()
	line, err := bufio.NewReader(stdout).ReadString('\n')
	require.NoError(t, err)
	require.Equal(t, "ready 2001 2001 2001 [2001 2002]\n", line)

	look := helper(fmt.Sprintf("look %d", forwarder.Process.Pid))
	look.Path = copyForAnyUser(t, os.Args[0])
	look.SysProcAttr = &syscall.SysProcAttr{Credential: &syscall.Credential{Uid: 2001, Gid: 2001}}
	out, err := look.CombinedOutput()
	require.NoError(t, err, "%s", out)
	assert.Equal(t, "environ true\nmem true\nmaps true\nfd/0 true\n", string(out))
}

// The limits hold in the process that touches the user's files, and cannot be raised again.
func TestTheForwarderOfAnotherUserHasNoCoreFileAndLittleMemory(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("needs root")
	}
	start := func(mode string) *exec.Cmd {
		cmd := exec.Command(os.Args[0], "-test.run=^TestRunAsHelper$")
		cmd.Env = []string{runAsHelperEnv + "=" + mode}
		return cmd
	}
	hoard := start("become hoard")
	hoard.Env = append(hoard.Env, "GOMAXPROCS=256") // a large node: more threads
	out, err := hoard.CombinedOutput()
	// Which message the Go runtime ends with depends on the allocation that is refused: mostly
	// "out of memory", but its collector does not check all of its own and then crashes. The
	// status is 2 for both.
	var exit *exec.ExitError
	require.ErrorAs(t, err, &exit)
	assert.Equal(t, 2, exit.ExitCode())
	assert.Contains(t, string(out), "took 64 MiB")
	assert.NotContains(t, string(out), "took 1 GiB")

	cmd := start("become")
	stdin, err := cmd.StdinPipe()
	require.NoError(t, err)
	stdout, err := cmd.StdoutPipe()
	require.NoError(t, err)
	require.NoError(t, cmd.Start())
	defer func() { _ = stdin.Close(); _ = cmd.Wait() }()
	_, err = bufio.NewReader(stdout).ReadString('\n')
	require.NoError(t, err)
	limits, err := os.ReadFile(fmt.Sprintf("/proc/%d/limits", cmd.Process.Pid))
	require.NoError(t, err)
	fields := map[string]string{}
	for _, line := range strings.Split(string(limits), "\n") {
		if len(line) > 26 {
			fields[strings.TrimSpace(line[:26])] = strings.Join(strings.Fields(line[26:]), " ")
		}
	}
	// 1, not 0: the kernel ignores 0 when core_pattern is a pipe.
	assert.Equal(t, "1 1 bytes", fields["Max core file size"])
	limit, _, _ := strings.Cut(fields["Max data size"], " ")
	assert.Equal(t, limit+" "+limit+" bytes", fields["Max data size"])
	bytes, err := strconv.ParseUint(limit, 10, 64) // fails for "unlimited"
	require.NoError(t, err)
	assert.Greater(t, bytes, uint64(maxDataRunAs))
}
