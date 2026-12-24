package main

import (
	"errors"
	"fmt"
	"strconv"
	"strings"
)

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
		if err != nil || n == 1<<32-1 {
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
