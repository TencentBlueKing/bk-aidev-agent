//go:build !linux

package isolation

func Harden() error { return nil }
