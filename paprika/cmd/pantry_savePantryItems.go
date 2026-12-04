package cmd

import (
	"bytes"
	"fmt"
	"github.com/aarons22/paprika-tools/paprika/internal/output"
	"github.com/spf13/cobra"
	"io"
	"mime/multipart"
	"os"
	"path/filepath"
)

var (
	pantrySavePantryItemsCmd_data string
)

var pantrySavePantryItemsCmd = &cobra.Command{
	Use:   "savePantryItems",
	Short: "Create, update, or delete pantry items",
	Args:  cobra.NoArgs,
	RunE: func(cmd *cobra.Command, args []string) error {
		// commandspec:custom:start
		// Pantry writes are verified on v3 sync only.
		c, err := v3SyncClient(cmd)
		if err != nil {
			return err
		}
		// commandspec:custom:end
		pathParams := map[string]string{}
		queryParams := map[string]string{}
		var _mpBuf bytes.Buffer
		_mpWriter := multipart.NewWriter(&_mpBuf)
		var _mpErr error
		{
			var _mpFileBytes []byte
			_mpFileBytes, _mpErr = os.ReadFile(filepath.Clean(pantrySavePantryItemsCmd_data))
			if _mpErr != nil {
				return fmt.Errorf("reading file: %w", _mpErr)
			}
			var _mpPart io.Writer
			_mpPart, _mpErr = _mpWriter.CreateFormFile("data", filepath.Base(pantrySavePantryItemsCmd_data))
			if _mpErr != nil {
				return fmt.Errorf("creating form file: %w", _mpErr)
			}
			if _, _mpErr = _mpPart.Write(_mpFileBytes); _mpErr != nil {
				return fmt.Errorf("writing file content: %w", _mpErr)
			}
		}
		if _mpErr = _mpWriter.Close(); _mpErr != nil {
			return fmt.Errorf("closing multipart writer: %w", _mpErr)
		}
		resp, mpErr := c.DoMultipart("POST", "/pantry/", pathParams, queryParams, &_mpBuf, _mpWriter.FormDataContentType())
		if mpErr != nil {
			return mpErr
		}
		jsonMode, _ := cmd.Root().PersistentFlags().GetBool("json")
		noColor, _ := cmd.Root().PersistentFlags().GetBool("no-color")
		if jsonMode {
			fmt.Printf("%s\n", string(resp))
		} else {
			if err := output.PrintTable(resp, noColor); err != nil {
				fmt.Println(string(resp))
			}
		}
		return nil
	},
}

func init() {
	pantryCmd.AddCommand(pantrySavePantryItemsCmd)
	pantrySavePantryItemsCmd.Flags().StringVar(&pantrySavePantryItemsCmd_data, "data", "", "Path to a gzip-compressed JSON array of complete pantry records")
	pantrySavePantryItemsCmd.MarkFlagRequired("data")
}
