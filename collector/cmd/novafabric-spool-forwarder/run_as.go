package main

import (
	"errors"
	"fmt"
	"math"
	"strconv"
	"strings"
)

// maxFilesRunAs is how many entries a spool directory of another user may hold. That user can
// put any number there, or mount a filesystem whose listing never ends. The drain of such a
// spool fails, and the spool is kept. A drain of 457,000 files stayed 100 MiB under maxDataRunAs.
const maxFilesRunAs = 500_000

// maxFiles is the limit for the spool of these options; 0 is none.
func (o *options) maxFiles() int {
	if o.runAs == "" {
		return 0
	}
	return maxFilesRunAs
}

// identity is the user --run-as names: numbers, because the user may have been removed, and
// because this binary, built without cgo, does not see the users of a directory service.
type identity struct {
	uid    int
	groups []int // the primary group first
}

// parseRunAs reads UID:GID[,GID...], the numbers `id -u` and `id -G` print.
func parseRunAs(s string) (identity, error) {
	bad := fmt.Errorf("--run-as %q is not UID:GID[,GID...]", s)
	uid, gids, ok := strings.Cut(s, ":")
	if !ok {
		return identity{}, bad
	}
	var id identity
	for i, field := range strings.Split(uid+","+gids, ",") {
		// The highest number means "leave it as it is" to the kernel.
		n, err := strconv.ParseUint(field, 10, 32)
		if err != nil || n == 1<<32-1 || n > math.MaxInt { // int has 32 bits in some builds
			return identity{}, bad
		}
		if i == 0 {
			id.uid = int(n)
		} else {
			id.groups = append(id.groups, int(n))
		}
	}
	if id.uid == 0 {
		return identity{}, errors.New("--run-as is for giving up root's privileges; it does not take user 0")
	}
	return id, nil
}
