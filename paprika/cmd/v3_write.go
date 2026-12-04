package cmd

import (
	"bytes"
	"compress/gzip"
	"encoding/json"
	"fmt"
	"mime/multipart"
	"os"
	"strings"

	"github.com/spf13/cobra"
)

// commandspec:custom:start
var savedSearchRulesFile string
var savedSearchUID string
var savedSearchSortOrder int
var savedSearchOrderFlag int

var savedSearchSaveCmd = &cobra.Command{
	Use: "saveSavedSearch <name>", Short: "Create or update a saved advanced search", Args: cobra.ExactArgs(1),
	RunE: func(cmd *cobra.Command, args []string) error {
		name := strings.TrimSpace(args[0])
		if name == "" {
			return fmt.Errorf("saved search name must not be empty")
		}
		rules, err := os.ReadFile(savedSearchRulesFile)
		if err != nil {
			return err
		}
		var parsed struct {
			Match string            `json:"match"`
			Nodes []json.RawMessage `json:"nodes"`
		}
		if err := json.Unmarshal(rules, &parsed); err != nil {
			return fmt.Errorf("parsing rules: %w", err)
		}
		if (parsed.Match != "all" && parsed.Match != "any") || parsed.Nodes == nil {
			return fmt.Errorf("rules must contain match (all or any) and nodes (array)")
		}
		uid := savedSearchUID
		if uid == "" {
			generated, err := newCookbookUID()
			if err != nil {
				return err
			}
			uid = strings.ToUpper(generated)
		}
		search := map[string]any{
			"uid": uid, "name": name, "order_flag": savedSearchOrderFlag,
			"sort_order": savedSearchSortOrder, "rules": string(rules),
		}
		payload, err := json.Marshal([]map[string]any{search})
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
		api, err := v3SyncClient(cmd)
		if err != nil {
			return err
		}
		response, err := api.DoMultipart("POST", "/recipesearches/", nil, nil, &body, multipartWriter.FormDataContentType())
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
			return fmt.Errorf("Paprika did not accept saved search: %s", response)
		}
		outputBody, err := json.Marshal(map[string]any{"result": true, "saved_search": search})
		if err != nil {
			return err
		}
		return printV3Response(cmd, outputBody)
	},
}

func init() {
	savedSearchesCmd.AddCommand(savedSearchSaveCmd)
	savedSearchSaveCmd.Flags().StringVar(&savedSearchRulesFile, "rules-file", "", "Path to a JSON rule tree")
	savedSearchSaveCmd.Flags().StringVar(&savedSearchUID, "uid", "", "Existing saved-search UID to update")
	savedSearchSaveCmd.Flags().IntVar(&savedSearchSortOrder, "sort-order", 0, "Search result sort order")
	savedSearchSaveCmd.Flags().IntVar(&savedSearchOrderFlag, "order-flag", 0, "Saved search display order")
	savedSearchSaveCmd.MarkFlagRequired("rules-file")
}

// commandspec:custom:end
