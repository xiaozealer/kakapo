// Kakapo's Linux and Windows (WSL2) installers share the same Linux payload.
// Only the dependency installer needs a network connection.
package main

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	_ "embed"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
)

//go:embed studio.tar.gz
var payload []byte

//go:embed setup.sh
var script string

//go:embed GO-LICENSE
var license string

var version, digest string

func run(phase string, in io.Reader) error {
	args := []string{"-c", script, "kakapo", phase, version, digest}
	var cmd *exec.Cmd
	if runtime.GOOS == "windows" {
		wsl := filepath.Join(os.Getenv("SystemRoot"), "System32", "wsl.exe")
		cmd = exec.Command(wsl, append([]string{"--exec", "/bin/bash"}, args...)...)
	} else {
		cmd = exec.Command("/bin/bash", args...)
	}
	cmd.Stdin, cmd.Stdout, cmd.Stderr = in, os.Stdout, os.Stderr
	return cmd.Run()
}

func setup() error {
	fmt.Println("Kakapo", version, runtime.GOOS, runtime.GOARCH)
	if runtime.GOOS == "windows" {
		fmt.Println("Requires a configured x86-64 WSL2 distribution with Bash. Uses the default distribution.")
	}
	if fmt.Sprintf("%x", sha256.Sum256(payload)) != digest {
		return fmt.Errorf("damaged installer, download it again")
	}
	if len(os.Args) > 1 {
		switch os.Args[1] {
		case "--verify":
			fmt.Println("Embedded archive verified:", digest)
		case "--license":
			fmt.Println(license)
		default:
			return fmt.Errorf("run without arguments to install, or use --verify or --license")
		}
		return nil
	}
	fmt.Println("Installs in ~/.local/share/kakapo. Downloads about 6 GB of dependencies. Models are optional.")
	fmt.Print("Continue? [y/N] ")
	line, _ := bufio.NewReader(os.Stdin).ReadString('\n')
	switch strings.ToLower(strings.TrimSpace(line)) {
	case "y", "yes":
	default:
		fmt.Println("Cancelled.")
		return nil
	}
	// Keep the terminal attached during dependency setup for GPU and compiler prompts.
	if err := run("extract", bytes.NewReader(payload)); err != nil {
		return fmt.Errorf("could not unpack Kakapo: %w", err)
	}
	return run("install", os.Stdin)
}

func main() {
	err := setup()
	if err != nil {
		fmt.Fprintln(os.Stderr, "Setup failed:", err)
	}
	if runtime.GOOS == "windows" && len(os.Args) == 1 {
		fmt.Print("Press Enter to close.")
		bufio.NewReader(os.Stdin).ReadString('\n')
	}
	if err != nil {
		os.Exit(1)
	}
}
