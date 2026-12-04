package cmd

import "github.com/spf13/cobra"

var menusCmd = &cobra.Command{
	Use:   "menus",
	Short: "menus",
}

func init() {
	rootCmd.AddCommand(menusCmd)
}
