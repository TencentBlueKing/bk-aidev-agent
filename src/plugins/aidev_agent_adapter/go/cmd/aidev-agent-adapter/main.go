package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"

	"aidev/adapter/internal/entry"
	"aidev/adapter/internal/isolation"
	"aidev/adapter/internal/journal"
	"aidev/adapter/internal/platform"
	"aidev/adapter/internal/runner"
)

type config = platform.Config

func load(path string) (config, error) { return entry.Load(path) }
func serve(path string, resident bool, out io.Writer) error {
	return entry.LoadAndServe(path, resident, false, out)
}
func chat(path, run, thread string, after int64, out io.Writer) error {
	c, err := load(path)
	if err != nil {
		return err
	}
	return entry.Chat(c, run, thread, after, out)
}
func replay(path, run string, after int64, out io.Writer) error {
	c, err := load(path)
	if err != nil {
		return err
	}
	j, err := journal.Open(filepath.Join(c.Root, "journal"), c.Identity())
	if err != nil {
		return err
	}
	defer j.Close()
	enc := json.NewEncoder(out)
	enc.SetEscapeHTML(false)
	for {
		batch, err := j.Replay(run, after)
		if err != nil {
			return err
		}
		for _, e := range batch {
			if err = enc.Encode(e); err != nil {
				return err
			}
			after = e.Sequence
		}
		if len(batch) == 0 {
			return nil
		}
	}
}

func execute(args []string, out, stderr io.Writer) int {
	if len(args) == 1 && args[0] == "--version" {
		fmt.Fprintln(out, "aidev-agent-adapter", runner.Version)
		return 0
	}
	flags := flag.NewFlagSet("aidev-agent-adapter", flag.ContinueOnError)
	flags.SetOutput(io.Discard)
	path := flags.String("config", "", "configuration file")
	usage := func() int {
		fmt.Fprintln(stderr, "usage: aidev-agent-adapter [--config FILE] {serve [--runner]|sync|watch|chat --thread-id ID --run-id ID|replay --run-id ID [--after N]}")
		return 2
	}
	if flags.Parse(args) != nil || *path == "" && flags.Arg(0) != "serve" {
		return usage()
	}
	switch flags.Arg(0) {
	case "serve":
		resident := flags.Arg(1) == "--runner"
		if flags.NArg() > 2 || flags.NArg() == 2 && !resident || *path == "" && !resident {
			return usage()
		}
		if err := serve(*path, resident, out); err != nil {
			if errors.Is(err, context.Canceled) {
				return 130
			}
			if errors.Is(err, isolation.ErrMigration) {
				fmt.Fprintln(stderr, isolation.ErrMigration)
				return 1
			}
			fmt.Fprintln(stderr, "Adapter failed; check configuration, platform access and engine availability")
			return 1
		}
		return 0
	case "sync", "watch":
		if flags.NArg() != 1 {
			return usage()
		}
		c, err := load(*path)
		if err == nil {
			ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
			defer stop()
			client := platform.New(c, os.Getenv("AIDEV_ACCESS_TOKEN"), os.Getenv("AIDEV_APP_SECRET"))
			defer client.Close()
			err = client.Run(ctx, flags.Arg(0) == "watch", out, stderr)
			if ctx.Err() != nil {
				return 130
			}
		}
		if err != nil {
			if errors.Is(err, isolation.ErrMigration) {
				fmt.Fprintln(stderr, isolation.ErrMigration)
				return 1
			}
			fmt.Fprintln(stderr, "Adapter failed; check configuration, platform access and engine availability")
			return 1
		}
		return 0
	case "replay", "chat":
	default:
		return usage()
	}
	opts := flag.NewFlagSet(flags.Arg(0), flag.ContinueOnError)
	opts.SetOutput(io.Discard)
	run := opts.String("run-id", "", "run identifier")
	after := opts.Int64("after", 0, "last sequence")
	var thread string
	if flags.Arg(0) == "chat" {
		opts.StringVar(&thread, "thread-id", "", "thread identifier")
	}
	if opts.Parse(flags.Args()[1:]) != nil || opts.NArg() != 0 || *run == "" || flags.Arg(0) == "chat" && thread == "" {
		return usage()
	}
	var err error
	if flags.Arg(0) == "chat" {
		err = chat(*path, *run, thread, *after, out)
	} else {
		err = replay(*path, *run, *after, out)
	}
	if err != nil {
		if errors.Is(err, isolation.ErrMigration) {
			fmt.Fprintln(stderr, isolation.ErrMigration)
			return 1
		}
		fmt.Fprintln(stderr, "Adapter failed; check configuration, platform access and engine availability")
		return 1
	}
	return 0
}
func main() { os.Exit(execute(os.Args[1:], os.Stdout, os.Stderr)) }
