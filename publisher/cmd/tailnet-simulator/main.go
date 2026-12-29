// Command tailnet-simulator runs the fictional tailnet for tests in another language. It
// prints its address, and ends when its input closes.
package main

import (
	"fmt"
	"io"
	"log"
	"os"

	"bunnyui/publisher/internal/tailnet"
	"tailscale.com/envknob"
)

func main() {
	log.SetOutput(io.Discard)
	envknob.SetNoLogsNoSupport()
	address := "127.0.0.1:0"
	if len(os.Args) > 1 {
		address = os.Args[1]
	}
	simulated, err := tailnet.Start(address)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	defer simulated.Close()
	fmt.Println(simulated.URL())
	io.Copy(io.Discard, os.Stdin)
}
