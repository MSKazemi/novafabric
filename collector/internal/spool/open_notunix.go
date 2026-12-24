//go:build !unix

package spool

import "os"

const openUnfollowed = 0

func makeBlocking(*os.File) error { return nil }
