package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"

	"aidev/adapter/internal/entry"
	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/runner"
)

func execute(args []string, out, stderr io.Writer) int {
	if len(args) == 1 && args[0] == "--version" {
		fmt.Fprintln(out, "aidev-openclaw-adapter", runner.Version)
		return 0
	}
	flags := flag.NewFlagSet("aidev-openclaw-adapter", flag.ContinueOnError)
	flags.SetOutput(io.Discard)
	path := flags.String("config", "", "configuration file")
	resident := flags.Bool("runner", false, "start runner")
	if flags.Parse(args) != nil || flags.NArg() != 0 || *path == "" && !*resident {
		fmt.Fprintln(stderr, "usage: aidev-openclaw-adapter [--config FILE] [--runner]")
		return 2
	}
	err := entry.LoadAndServe(*path, *resident, true, out)
	if err == nil {
		return 0
	}
	if errors.Is(err, context.Canceled) {
		return 130
	}
	if errors.Is(err, isolation.ErrMigration) {
		fmt.Fprintln(stderr, isolation.ErrMigration)
		return 1
	}
	fmt.Fprintln(stderr, "OpenClaw adapter exited with error")
	return 1
}
func main() { os.Exit(execute(os.Args[1:], os.Stdout, os.Stderr)) }
