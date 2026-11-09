package cmd

import (
	"bytes"
	"compress/gzip"
	"crypto/rand"
	"encoding/json"
	"fmt"
	"mime/multipart"
	"os"
	"strings"
	"time"

	"github.com/aarons22/paprika-tools/paprika/internal/client"
	"github.com/aarons22/paprika-tools/paprika/internal/output"
	"github.com/spf13/cobra"
)

// commandspec:custom:start
var cookbooksCmd = &cobra.Command{Use: "cookbooks", Short: "Paprika 4 cookbooks"}
var cookbookOrderFlag int

func cookbookClient(cmd *cobra.Command) (*client.Client, error) {
	baseURL, _ := cmd.Root().PersistentFlags().GetString("base-url")
	baseURL = strings.TrimRight(baseURL, "/")
	switch {
	case strings.HasSuffix(baseURL, "/v2/sync"):
		baseURL = strings.TrimSuffix(baseURL, "/v2/sync") + "/v3/sync"
	case strings.HasSuffix(baseURL, "/v3/sync"):
	default:
		return nil, fmt.Errorf("cookbooks require a base URL ending in /v2/sync or /v3/sync")
	}
	return client.NewClient(baseURL, os.Getenv("PAPRIKA_TOKEN")), nil
}

func printCookbookResponse(cmd *cobra.Command, response []byte) error {
	jsonMode, _ := cmd.Root().PersistentFlags().GetBool("json")
	if jsonMode {
		fmt.Println(string(response))
		return nil
	}
	noColor, _ := cmd.Root().PersistentFlags().GetBool("no-color")
	if err := output.PrintTable(response, noColor); err != nil {
		fmt.Println(string(response))
	}
	return nil
}

func newCookbookUID() (string, error) {
	var data [16]byte
	if _, err := rand.Read(data[:]); err != nil {
		return "", err
	}
	data[6] = (data[6] & 0x0f) | 0x40
	data[8] = (data[8] & 0x3f) | 0x80
	return fmt.Sprintf("%x-%x-%x-%x-%x", data[:4], data[4:6], data[6:8], data[8:10], data[10:]), nil
}

var cookbooksListCmd = &cobra.Command{
	Use: "listCookbooks", Short: "List cookbooks", Args: cobra.NoArgs,
	RunE: func(cmd *cobra.Command, _ []string) error {
		c, err := cookbookClient(cmd)
		if err != nil {
			return err
		}
		response, err := c.Do("GET", "/cookbooks/", nil, nil, nil)
		if err != nil {
			return err
		}
		return printCookbookResponse(cmd, response)
	},
}

var cookbooksCreateCmd = &cobra.Command{
	Use: "createCookbook <name>", Short: "Create a cookbook", Args: cobra.ExactArgs(1),
	RunE: func(cmd *cobra.Command, args []string) error {
		name := strings.TrimSpace(args[0])
		if name == "" {
			return fmt.Errorf("cookbook name must not be empty")
		}
		uid, err := newCookbookUID()
		if err != nil {
			return err
		}
		payload, err := json.Marshal([]map[string]any{{
			"uid": uid, "name": name, "order_flag": cookbookOrderFlag,
			"is_default": false, "shared_uid": nil, "owner_uid": nil, "shared_name": nil,
			"created": time.Now().UTC().Format("2006-01-02 15:04:05"),
		}})
		if err != nil {
			return err
		}
		var compressed bytes.Buffer
		writer := gzip.NewWriter(&compressed)
		if _, err := writer.Write(payload); err != nil {
			return err
		}
		if err := writer.Close(); err != nil {
			return err
		}
		var body bytes.Buffer
		multipartWriter := multipart.NewWriter(&body)
		part, err := multipartWriter.CreateFormFile("data", "data")
		if err != nil {
			return err
		}
		if _, err := part.Write(compressed.Bytes()); err != nil {
			return err
		}
		if err := multipartWriter.Close(); err != nil {
			return err
		}
		c, err := cookbookClient(cmd)
		if err != nil {
			return err
		}
		response, err := c.DoMultipart("POST", "/cookbooks/", nil, nil, &body, multipartWriter.FormDataContentType())
		if err != nil {
			return err
		}
		var result struct {
			Result bool `json:"result"`
		}
		if err := json.Unmarshal(response, &result); err != nil {
			return err
		}
		if !result.Result {
			return fmt.Errorf("Paprika did not accept cookbook creation: %s", response)
		}
		outputBody, err := json.Marshal(map[string]any{
			"result": true,
			"cookbook": map[string]any{
				"uid": uid, "name": name, "order_flag": cookbookOrderFlag,
			},
		})
		if err != nil {
			return err
		}
		return printCookbookResponse(cmd, outputBody)
	},
}

func init() {
	rootCmd.AddCommand(cookbooksCmd)
	cookbooksCmd.AddCommand(cookbooksListCmd, cookbooksCreateCmd)
	cookbooksCreateCmd.Flags().IntVar(&cookbookOrderFlag, "order-flag", 0, "Display ordering hint")
}

// commandspec:custom:end
