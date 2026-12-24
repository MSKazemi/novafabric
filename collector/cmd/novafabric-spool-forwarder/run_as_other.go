//go:build !linux

package main

import "errors"

func become(identity) error { return errors.New("--run-as is supported on Linux only") }
