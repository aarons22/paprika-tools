package cmd

import "github.com/spf13/cobra"

// commandspec:custom:start
var pantryLocationsCmd = &cobra.Command{Use: "pantrylocations", Short: "Paprika 4 pantry locations"}
var savedSearchesCmd = &cobra.Command{Use: "recipesearches", Short: "Paprika 4 saved searches"}

func v3ListCommand(use, short, path string) *cobra.Command {
	return &cobra.Command{
		Use: use, Short: short, Args: cobra.NoArgs,
		RunE: func(cmd *cobra.Command, _ []string) error {
			client, err := v3SyncClient(cmd)
			if err != nil {
				return err
			}
			response, err := client.Do("GET", path, nil, nil, nil)
			if err != nil {
				return err
			}
			return printV3Response(cmd, response)
		},
	}
}

func init() {
	rootCmd.AddCommand(pantryLocationsCmd, savedSearchesCmd)
	pantryLocationsCmd.AddCommand(v3ListCommand("listPantryLocations", "List pantry locations", "/pantrylocations/"))
	savedSearchesCmd.AddCommand(v3ListCommand("listSavedSearches", "List saved searches", "/recipesearches/"))
}

// commandspec:custom:end
