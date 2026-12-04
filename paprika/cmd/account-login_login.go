// commandspec:custom:start
package cmd

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"

	"github.com/aarons22/paprika-tools/paprika/internal"
	"github.com/spf13/cobra"
)

var (
	loginEmail    string
	loginPassword string
	// loginURL is a variable so tests can point it at a local server.
	loginURL = "https://www.paprikaapp.com/api/v1/account/login/"
)

// paprikaLogin exchanges credentials for a bearer token. Paprika's login
// endpoint reads form fields (plus Basic auth), not a JSON body.
func paprikaLogin(email, password string) (string, error) {
	form := url.Values{"email": {email}, "password": {password}}
	req, err := http.NewRequest("POST", loginURL, strings.NewReader(form.Encode()))
	if err != nil {
		return "", err
	}
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	req.SetBasicAuth(email, password)
	resp, err := (&http.Client{Timeout: 30 * time.Second}).Do(req)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(resp.Body)
	if err != nil {
		return "", err
	}
	// Extract token from {"result": {"token": "..."}}
	var parsed struct {
		Result struct {
			Token string `json:"token"`
		} `json:"result"`
	}
	if resp.StatusCode >= 300 || json.Unmarshal(body, &parsed) != nil || parsed.Result.Token == "" {
		return "", fmt.Errorf("login failed (HTTP %d): %s", resp.StatusCode, string(body))
	}
	return parsed.Result.Token, nil
}

var accountLoginLoginCmd = &cobra.Command{
	Use:   "login",
	Short: "Authenticate and save a Bearer token to ~/.config/paprika/config.yaml",
	Long: `Authenticate with the Paprika API and save the resulting Bearer token to
~/.config/paprika/config.yaml (mode 0600). Subsequent commands will read
the token from that file automatically.`,
	Args: cobra.NoArgs,
	RunE: func(cmd *cobra.Command, args []string) error {
		if loginEmail == "" || loginPassword == "" {
			return fmt.Errorf("--email and --password are required")
		}

		token, err := paprikaLogin(loginEmail, loginPassword)
		if err != nil {
			return err
		}

		cfg := &internal.Config{Token: token}
		path, err := internal.Save("paprika", cfg)
		if err != nil {
			return fmt.Errorf("saving token: %w", err)
		}

		fmt.Fprintf(os.Stderr, "Token saved to %s\n", path)
		return nil
	},
}

func init() {
	accountLoginCmd.AddCommand(accountLoginLoginCmd)
	accountLoginLoginCmd.Flags().StringVar(&loginEmail, "email", "", "Paprika account email (required)")
	accountLoginLoginCmd.Flags().StringVar(&loginPassword, "password", "", "Paprika account password (required)")
}

// commandspec:custom:end
