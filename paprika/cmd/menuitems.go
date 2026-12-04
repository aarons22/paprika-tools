package cmd

import "github.com/spf13/cobra"

var menuitemsCmd = &cobra.Command{
	Use:   "menuitems",
	Short: "menuitems",
}

func init() {
	rootCmd.AddCommand(menuitemsCmd)
}
