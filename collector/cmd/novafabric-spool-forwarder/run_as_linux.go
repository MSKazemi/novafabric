package main

import (
	"errors"
	"fmt"
	"os"
	"runtime"
	"runtime/debug"
	"strconv"
	"strings"
	"syscall"
)

// maxDataRunAs is the most memory (bytes of private data) a forwarder of another user takes on top
// of what it has when it becomes that user. It is not a total: in a cgo build the stack of each
// thread (8 MiB, or what "ulimit -s" says) counts as data though it is hardly used, and on a node
// with 256 processors the runtime has 68 threads by then.
const maxDataRunAs = 192 << 20

// maxProcsRunAs is the most processors it uses, so that few threads are added to those.
const maxProcsRunAs = 4

// become turns this process, started by root, into one of the given user for good.
//
// The Slurm epilog uses it to drain a spool that belongs to the job's user, who may have put
// links or FIFOs there, and who must not learn the node's NATS password that this process
// holds. The kernel closes a process that changes its user (its memory, environment and
// descriptors) to the other processes of that user: it is no longer "dumpable". That ends
// with the next exec, so this is done here. setpriv(1) in front of the forwarder leaves it
// open, also when the user may not read the binary.
func become(id identity) error {
	if os.Geteuid() != 0 {
		return errors.New("--run-as needs root")
	}
	// With 1, a debugging aid, the kernel does not close the process.
	raw, err := os.ReadFile("/proc/sys/fs/suid_dumpable")
	if err != nil {
		return fmt.Errorf("--run-as: %w", err)
	}
	if strings.TrimSpace(string(raw)) == "1" {
		return errors.New("--run-as: fs.suid_dumpable is 1, so the user could read the NATS password from this process")
	}
	// Some core-file handlers give the file to the user. The process is closed to them below;
	// this is for the moment before. The limit is 1 and not 0 because the kernel does not
	// apply it when core_pattern is a pipe (core(5)), with one exception: at exactly 1 it
	// makes no dump (fs/coredump.c). As the size of a file, 1 byte is as good as 0.
	if err := syscall.Setrlimit(syscall.RLIMIT_CORE, &syscall.Rlimit{Cur: 1, Max: 1}); err != nil {
		return fmt.Errorf("--run-as: turn off core files: %w", err)
	}
	// What the user puts in the spool must not take the node's memory: this process is
	// outside the job's limit. The Go runtime ends it with status 2 at the limit, so the
	// collector is told to work harder before that. Before Linux 4.7 it has no effect.
	runtime.GOMAXPROCS(min(maxProcsRunAs, runtime.GOMAXPROCS(0)))
	data, err := dataSize()
	if err != nil {
		return fmt.Errorf("--run-as: %w", err)
	}
	data += maxDataRunAs
	if err := syscall.Setrlimit(syscall.RLIMIT_DATA, &syscall.Rlimit{Cur: data, Max: data}); err != nil {
		return fmt.Errorf("--run-as: limit memory: %w", err)
	}
	debug.SetMemoryLimit(maxDataRunAs) // a total, of the Go heap: about 64 MiB below the other
	// The user last: without root the groups cannot be changed. Each call changes all threads.
	if err := syscall.Setgroups(id.groups); err != nil {
		return fmt.Errorf("--run-as: set groups %v: %w", id.groups, err)
	}
	if err := syscall.Setresgid(id.groups[0], id.groups[0], id.groups[0]); err != nil {
		return fmt.Errorf("--run-as: set group %d: %w", id.groups[0], err)
	}
	if err := syscall.Setresuid(id.uid, id.uid, id.uid); err != nil {
		return fmt.Errorf("--run-as: set user %d: %w", id.uid, err)
	}
	if syscall.Setresuid(0, 0, 0) == nil {
		return errors.New("--run-as: root's privileges could be taken back")
	}
	// With 2, the usual fs.suid_dumpable, the user cannot look in, but a core dump still goes
	// to root's handler. With 0 there is none.
	_, _, _ = syscall.RawSyscall(syscall.SYS_PRCTL, syscall.PR_SET_DUMPABLE, 0, 0)
	dumpable, _, errno := syscall.RawSyscall(syscall.SYS_PRCTL, syscall.PR_GET_DUMPABLE, 0, 0)
	if errno != 0 || dumpable != 0 {
		return errors.New("--run-as: the kernel left this process open to the user's other processes")
	}
	return nil
}

// dataSize is what the kernel compares with RLIMIT_DATA, for this process.
func dataSize() (uint64, error) {
	raw, err := os.ReadFile("/proc/self/statm")
	if err != nil {
		return 0, err
	}
	fields := strings.Fields(string(raw))
	if len(fields) < 6 {
		return 0, fmt.Errorf("/proc/self/statm: %q", raw)
	}
	pages, err := strconv.ParseUint(fields[5], 10, 64)
	return pages * uint64(os.Getpagesize()), err
}
