package main

import (
	"errors"
	"fmt"
	"os"
	"strings"
	"syscall"
)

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
	// Some core-file handlers give the file to the user.
	if err := syscall.Setrlimit(syscall.RLIMIT_CORE, &syscall.Rlimit{}); err != nil {
		return fmt.Errorf("--run-as: turn off core files: %w", err)
	}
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
	dumpable, _, errno := syscall.RawSyscall(syscall.SYS_PRCTL, syscall.PR_GET_DUMPABLE, 0, 0)
	if errno != 0 || dumpable == 1 {
		return errors.New("--run-as: the kernel left this process open to the user's other processes")
	}
	return nil
}
