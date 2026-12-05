# Paprika

Tools for interacting with the [Paprika Recipe Manager](https://www.paprikaapp.com).

| | What it is |
|---|---|
| [`openapi.yaml`](./openapi.yaml) | OpenAPI 3.0.3 spec — machine-readable definition of the unofficial Paprika API |
| [`paprika/`](./paprika/) | Go CLI — resource-grouped commands with table + JSON output and shell completions |
| [`paprika_mcp/`](./paprika_mcp/) | Python FastMCP server — exposes Paprika data as MCP tools for AI agents |

---

## CLI

### Install

**Build from source** (requires Go 1.21+):

```bash
git clone https://github.com/aarons22/paprika-tools
cd paprika-tools/paprika
go build -o paprika .
mv paprika /usr/local/bin/
```

**go install** (once the repo is tagged):

```bash
go install github.com/aarons22/paprika-tools/paprika@latest
```

### Authenticate

```bash
paprika account login --email you@example.com --password yourpassword
```

The token is saved automatically to `~/.config/paprika/config.yaml` (mode 0600). All subsequent commands read it from there — no manual copy-paste required.

The token is also accepted via the `PAPRIKA_TOKEN` environment variable.

### Commands

```
paprika account login                    # authenticate and get a Bearer token

paprika recipes listRecipes              # all recipes as {uid, hash} pairs
paprika recipes getRecipe <uid>          # full recipe details
paprika recipes upsertRecipe <uid>       # create or update a recipe (gzip multipart)

paprika cookbooks listCookbooks           # list Paprika 4 cookbooks
paprika cookbooks createCookbook <name>   # create a cookbook (optional --order-flag)

paprika categories listCategories        # all recipe categories

paprika grocerylists listGroceryLists    # all grocery lists
paprika groceries listGroceryItems       # all grocery items across all lists
paprika groceries createGroceryItems     # add or update grocery items (gzip multipart)

paprika meals listMealPlans              # full meal calendar
paprika meals createMealPlans            # add or update meal plan entries (gzip multipart)

paprika menus listMenus                   # reusable saved menus
paprika menus createMenus                 # add or update menus (gzip multipart)
paprika menuitems listMenuItems            # items across all saved menus
paprika menuitems createMenuItems          # add or update menu items (gzip multipart)

paprika pantry listPantryItems           # pantry inventory
paprika pantry savePantryItems --data items.gz # add, update or delete (deleted: true) pantry items (gzip multipart, v3)
paprika pantrylocations listPantryLocations # Paprika 4 pantry locations
paprika recipesearches listSavedSearches  # saved advanced searches
paprika recipesearches saveSavedSearch <name> --rules-file rules.json

paprika status getSyncStatus             # change counters for all resource types
```

Full recipe responses include `cookbook_uid`. When updating a recipe through
`upsertRecipe`, include that field in the full recipe object to retain its
cookbook assignment.

### Output & global flags

```bash
# Raw JSON (pipe-friendly)
paprika recipes listRecipes --json | jq '.[].uid'

# Override API base URL
paprika recipes listRecipes --base-url https://www.paprikaapp.com/api/v2/sync

# Disable colour
paprika recipes listRecipes --no-color

# Shell completions (bash, zsh, or fish)
paprika completion bash >> ~/.bashrc
```

---

## MCP Server

FastMCP server that exposes Paprika data as tools for AI agents (Claude, Cursor, etc.).

### Quick Install (macOS)

```bash
curl -sSL https://raw.githubusercontent.com/aarons22/paprika-tools/main/install.sh | bash
```

Then run:

```bash
paprika-mcp setup
paprika-mcp install
```

If `paprika-mcp` isn't on your PATH, use:

```bash
$HOME/.local/bin/paprika-mcp --help
```

### CLI Commands

| Command | Description |
|---------|-------------|
| `paprika-mcp setup` | Interactive credential and port setup |
| `paprika-mcp run` | Run the MCP server in the foreground |
| `paprika-mcp install` | Install as a macOS LaunchAgent (background service) |
| `paprika-mcp uninstall` | Remove the LaunchAgent |
| `paprika-mcp update` | Pull latest changes, reinstall, and restart the LaunchAgent |
| `paprika-mcp status` | Check LaunchAgent status |
| `paprika-mcp logs` | View server logs |

### Available Tools

| Tool | Description |
|------|-------------|
| `get_sync_status` | Get change counters for all resource types |
| `list_recipes` | List all recipes as lightweight `{uid, hash}` pairs |
| `list_cookbook_recipes(cookbook_uid, category?, name_query?, ...)` | Browse indexed recipe summaries in a cookbook |
| `get_recipe(uid)` | Get full recipe details by UID |
| `create_recipe(name, ingredients?, directions?, ...)` | Create a recipe with optional cookbook UID, categories, times, source and notes |
| `update_recipe(uid, changes)` | Edit selected fields while retaining the rest of the recipe |
| `set_recipe_photo(uid, image_url? \| image_base64? \| file_path?)` | Upload a recipe's main photo from a URL, base64 data or a local file |
| `list_cookbooks` | List cookbooks with UIDs and default status |
| `create_cookbook(name, order_flag?)` | Create a non-default cookbook |
| `list_categories(cookbook_uid?)` | List categories across all cookbooks or within one cookbook |
| `list_pantry_locations` | List pantry locations |
| `list_pantry_items(location_uid?, include_out_of_stock?)` | List pantry items, optionally by location |
| `add_pantry_items(items, location_name?)` | Add items to a pantry location by name; restocks out-of-stock ones |
| `remove_pantry_items(names, location_name?, out_of_stock_only?)` | Delete pantry items by name, or mark them out of stock |
| `list_saved_searches` | List saved advanced searches |
| `save_saved_search(name, rules, sort_order?, order_flag?, uid?)` | Create or update a saved advanced search |
| `list_grocery_lists` | List all grocery lists |
| `list_grocery_items(list_uid, include_checked?)` | List grocery items for a specific list |
| `list_meal_plans(start_date?, end_date?)` | List meal plan entries, optionally filtered by date |
| `get_meals_for_date(date)` | Get meal plan entries for a specific date |
| `list_meal_types` | List meal types, including custom ones |
| `plan_meals(meals)` | Put recipes or text-only meals on the plan by date and meal type name; skips ones already planned |
| `remove_planned_meals(date, names, meal?)` | Take meals off one day's plan by name |
| `list_menus` | List reusable saved menus |
| `list_menu_items(menu_uid?)` | List saved-menu items, optionally filtered by menu |
| `create_menu(name, days, ...)` | Create a reusable saved menu |
| `add_menu_item(menu_uid, name, day, ...)` | Add a recipe or text-only item to a menu |
| `add_grocery_item(list_uid, name, ...)` | Add a grocery item to a specific list |

### Remote server (claude.ai connector)

`paprika_remote.py:mcp` (which loads `paprika_mcp/remote.py`) is a hosted variant for FastMCP Cloud / Prefect Horizon that you add in claude.ai as a custom connector. Its tools are task-shaped: they take grocery list and pantry location names instead of UIDs, default to your default list or location, and return compact, readable results.

| Tool | What it does |
|------|--------------|
| `get_week_plan(start_date?, days?)` | Meal plan day by day, empty days included |
| `plan_meals(meals)` | Plan recipes (by UID) or text-only meals by date and meal type, e.g. a whole week at once; skips ones already planned |
| `remove_planned_meals(date, names, meal?)` | Take meals off a day's plan by name; the recipes are untouched |
| `find_recipes(query?, ingredients?, category?, cookbook?, favorites_only?, limit?)` | Search by name words, ingredients, category, cookbook or favorites |
| `find_recipes_using(ingredients, exclude_recipe_uids?, limit?)` | Find recipes using any named ingredient, with matching ingredient lines |
| `find_recipes_for_leftovers(recipe_uid, ingredients?, exclude_recipe_uids?, limit?)` | Suggest different dishes for possible extra ingredients from a chosen recipe |
| `get_recipe(uid)` | Readable recipe: ingredients and directions as lists, plus servings, times, difficulty, rating, favorite, cookbook, categories, nutrition, source and notes |
| `create_recipe(name, ingredients?, directions?, ...)` | Create a recipe and return its UID |
| `update_recipe(uid, changes)` | Update selected recipe fields, preserving all other fields |
| `set_recipe_photo(uid, image_url? \| image_base64?)` | Upload a recipe's main photo from a public image URL or base64 data |
| `list_cookbooks()` / `create_cookbook(name, order_flag?)` | List or create cookbooks |
| `list_categories(cookbook_uid?)` | List categories, optionally within a cookbook |
| `list_saved_searches()` / `save_saved_search(name, rules, sort_order?, order_flag?, uid?)` | List, create or update saved searches |
| `list_menus()` / `list_menu_items(menu_uid?)` | Browse reusable saved menus and their items |
| `create_menu(name, days, notes?, order_flag?)` / `add_menu_item(menu_uid, name, day, ...)` | Build reusable saved menus |
| `list_grocery_items(list_name?, include_checked?)` | What's on a list, grouped by aisle |
| `add_grocery_items(items, list_name?)` | Add several items at once; skips ones already on the list |
| `add_recipe_to_grocery_list(uid, list_name?, exclude?, skip_pantry_items?)` | Add a recipe's ingredients, linked to the recipe; flags or skips what's in your pantry |
| `check_off_grocery_items(names, list_name?, checked?)` | Check items off by name, or put them back |
| `list_pantry_items(location_name?, include_out_of_stock?)` | What's in the pantry, grouped by location |
| `add_pantry_items(items, location_name?)` | Add items to a pantry location (e.g. Freezer); skips ones already in stock |
| `remove_pantry_items(names, location_name?, out_of_stock_only?)` | Delete pantry items by name, or just mark them out of stock |
| `get_sync_status()` | Connection check (change counters, not item counts) |
| `delete_my_stored_data()` | Delete your stored recipe index (see below); your Paprika account is unchanged |

The suggestion tools are read-only and use the same background recipe index as `find_recipes`. `find_recipes_for_leftovers` skips common staples and proteins unless you name an ingredient explicitly. Results include a simple variety assessment and may be incomplete while indexing runs. Paprika does not provide package sizes or actual leftover amounts. Use `get_week_plan` to collect recipe UIDs to exclude from suggestions.

Recipe creation accepts optional description, notes, servings, prep and cook times,
categories, cookbook UID, source and source URL. Ingredients and directions are
newline-separated strings. For edits, pass only the fields to change in
`changes`, for example `{"notes": "Use less salt"}`. The server fetches and
preserves the other fields before saving. Setting `in_trash` to `true` moves a
recipe to Paprika's trash. `get_recipe(uid)` can read the result immediately;
hosted `find_recipes` may show the previous index until its next sync.

**Your Paprika password is not stored.** On connect, the server exchanges it for a Paprika token and discards it. The token travels sealed in the OAuth tokens held by the MCP client. When durable indexing is configured, a separate encrypted copy of the Paprika token is kept in Cloudflare R2 for up to 90 days after connection so the Worker can check for changes daily. The operator holds the encryption key and can decrypt it. Rotating `PAPRIKA_MCP_SECRET` revokes MCP connections; rotating `PAPRIKA_MCP_INDEX_SECRET` invalidates stored indexes and indexing tokens.

**Recipe search keeps an encrypted index of your recipes.** Paprika's API lists recipes only as `{uid, hash}` pairs, so full search requires fetching recipe details once. With the durable index Worker configured, a successful OAuth connection starts a Cloudflare Workflow. It fetches changed recipes in paced batches and saves each batch to KV; it keeps running independently of searches and FastMCP server instances. A daily scheduled check reads Paprika's `recipes` sync-status change counter. If it changed, the Workflow compares `{uid, hash}` stubs, fetches only new or changed recipe details, and removes deleted recipes. If it did not change, it renews the index's expiration without fetching recipe details. `find_recipes` reads the saved index and the Worker's pending count without listing recipe stubs itself. Reconnecting renews the token's 90-day window and starts a sync.
- The index contains names, categories, rating, times, favorite flag, cookbook and ingredient text. It is encrypted per account with `PAPRIKA_MCP_INDEX_SECRET`; its KV key contains a keyed hash of the Paprika email, not the email itself. The Worker also keeps an encrypted staging snapshot in R2 while the job runs, deleting it on completion. A daily cleanup removes staging snapshots left by failed jobs after one day. The operator can decrypt it.
- Each stored index expires 90 days after its last successful sync. The encrypted Paprika token stops working 90 days after the last connection and is removed by the next daily cleanup; scheduled checks do not extend its lifetime. `delete_my_stored_data` stops the active Workflow and deletes the index and token immediately.
- Without KV, the index lives only in memory and is rebuilt after every restart.
- With KV but without the durable Worker, the old request-triggered background indexer remains available for self-hosted deployments.

Sign-in attempts are rate limited (per IP, per email, and overall), so the login page can't be used to test stolen Paprika passwords in bulk.

#### Use the hosted instance (no setup)

If you don't want to host your own, you're welcome to use mine. In claude.ai: Settings → Connectors → Add custom connector, set the URL to **`https://paprika-mcp.fastmcp.app/mcp`**, name it something like "Unofficial Paprika MCP", then Connect and sign in with your Paprika account.

The sign-in page gives a short summary, links to this section, and asks you to agree to the stored index before connecting. Before you do, understand what you're trusting:
- **Your recipes are stored, encrypted, on storage I control, not on Paprika's.** To make search fast, the server keeps an encrypted index of your recipes (names, categories, ratings, times and ingredient text) in my Cloudflare account. The stored data can't be read on its own, but I hold the index secret that decrypts it, so you're trusting me with it. It's deleted 90 days after its last successful sync, or immediately when you ask Claude to "delete my stored data".
- **An encrypted Paprika token is stored for daily sync.** The index Worker uses it to check Paprika's recipe change counter and fetch changed recipes. The copy stops working 90 days after connection and is removed by the next daily cleanup, or immediately when you delete stored data. I hold its decryption key.
- **Your password passes through my server.** It's sent once to Paprika to get a token and is never stored or logged by this code. Still, you're trusting that the deployed server runs this repository's code. If that isn't acceptable, host your own (below). It takes a few minutes.
- **The hosting platform logs MCP requests.** FastMCP Cloud / Horizon keeps request and response logs for tool calls, so as the operator I can see the results of the tools you run. The sign-in page itself isn't an MCP request.
- **Best effort, unofficial.** This isn't affiliated with or endorsed by Paprika. It uses Paprika's undocumented API, which can change or break at any time, and the hosted instance comes with no uptime or support guarantees.
- **Disconnecting.** Remove the connector in claude.ai to stop using it, and claude.ai discards its copy of your token. Disconnecting alone does not stop daily sync or delete Cloudflare data. Ask Claude to delete your stored data before disconnecting if you want the index and stored token removed right away. Otherwise the token expires 90 days after connection; the index expires 90 days after its last successful sync. The server can't revoke an individual user's OAuth tokens, only everyone's at once by rotating its key.

#### Host your own

Environment variables:

| Variable | Value |
|----------|-------|
| `PAPRIKA_MCP_SECRET` | At least 32 random characters, e.g. `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `PAPRIKA_MCP_BASE_URL` | The server's public URL, e.g. `https://paprika-mcp.fastmcp.app` |
| `PAPRIKA_MCP_KV_ACCOUNT_ID` | Optional: your Cloudflare account ID, to store recipe indexes in KV |
| `PAPRIKA_MCP_KV_NAMESPACE_ID` | Optional: the KV namespace ID |
| `PAPRIKA_MCP_KV_API_TOKEN` | Optional: a Cloudflare API token with **Account → Workers KV Storage → Edit** permission |
| `PAPRIKA_MCP_INDEX_SECRET` | Optional: a separate random secret, at least 32 characters, shared with the index Worker as `INDEX_SECRET` |
| `PAPRIKA_MCP_INDEX_WORKER_URL` | Optional: HTTPS base URL of the deployed `index_worker/` Worker |

Set all three KV variables or none. Set both index Worker variables together, and only with KV. With durable indexing configured, the Worker must be deployed before the MCP server. The sign-in page discloses the stored index, 90-day token retention, and daily sync, and requires consent.

The Worker source and Cloudflare CLI configuration are in `index_worker/`. It binds to the same KV namespace as the MCP server (change the namespace ID in `cloudflare.config.ts` for your own account) and provisions an R2 staging bucket.

Deploy it with Workers Builds, so every push to `main` that touches `index_worker/` redeploys it. The build settings live in `index_worker/scripts/configure-builds.sh`, not the dashboard:
1. Connect the repo once: in the Cloudflare dashboard, Workers & Pages → Create → Import a repository, pick this repo, and name the Worker `paprika-index-worker`.
2. In `index_worker/`, run `npx cf auth login`, then `npm run configure-builds`. It sets the branch, root directory, build and deploy commands and watch paths, and turns off previews (they would share the production KV namespace). Re-run it after changing the script, or if the settings are edited in the dashboard.
3. Set the runtime secret: `npx cf workers secrets put INDEX_SECRET`, with the same value as `PAPRIKA_MCP_INDEX_SECRET`. Deploys keep it.

To deploy by hand instead, run `npm ci` and `npm run deploy` in `index_worker/`.

Then set `PAPRIKA_MCP_INDEX_WORKER_URL` to the Worker's URL and redeploy the MCP server. The Worker endpoint accepts only signed requests from the MCP server. Its daily 03:00 UTC trigger checks active accounts and cleans abandoned staging state.

Deploy on FastMCP Cloud / Horizon:
1. Create a hosted server from this repo, entrypoint `paprika_remote.py:mcp`, dependencies `pyproject.toml`.
2. Set the auth mode to **passthrough**. The server runs its own OAuth, so the gateway sign-in must not sit in front of it.
3. Add the secrets above and deploy.
4. In claude.ai: Settings → Connectors → Add custom connector → `https://<server>.fastmcp.app/mcp`, then Connect and sign in with Paprika.

Run it locally:

```bash
PAPRIKA_MCP_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(48))") \
PAPRIKA_MCP_BASE_URL=http://localhost:8000 \
fastmcp run paprika_remote.py:mcp --transport http --port 8000
```

### Config & Logs

- Config: `~/Library/Application Support/paprika-mcp/config.toml`
- Token cache: `~/Library/Application Support/paprika-mcp/.paprika_token.json`
- Recipe index: `~/Library/Application Support/paprika-mcp/recipe_index.json`
- Stdout log: `~/Library/Logs/paprika-mcp.out.log`
- Stderr log: `~/Library/Logs/paprika-mcp.err.log`

### Notes

- Write tools support grocery items, pantry items, reusable saved menus, cookbooks, and saved searches
- Both servers advertise the Paprika app icon (`paprika_mcp/assets/icon.png`, 256×256) as an inline data URI in their MCP server info
- The Paprika API is unofficial and undocumented; see [`API_REFERENCE.md`](./API_REFERENCE.md) for details
- Tokens are cached on disk and refreshed automatically on 401
- `list_cookbook_recipes` builds a local summary index on first use because Paprika lists only recipe UID/hash pairs. The first call fetches every recipe detail and may take a while; later calls fetch only changed hashes. It retries HTTP 429 responses, saves partial progress if the build is interrupted, and paginates results.
- Saved-search rules are passed as a JSON object in MCP and as a JSON file in the CLI. The CLI uses `--uid` to update an existing search. See [`API_REFERENCE.md`](./API_REFERENCE.md) for a rule-tree example.

---

## OpenAPI Spec

`openapi.yaml` is the authoritative machine-readable definition of the Paprika API. It covers authentication, recipes, cookbooks, categories, grocery lists and items, meal plans, reusable saved menus, pantry and pantry locations, saved searches, and sync status. Cookbooks, pantry locations, and saved searches use Paprika's v3 sync endpoints.

Use it with any OpenAPI-compatible tooling — code generators, HTTP clients, documentation renderers, or to regenerate the CLI:

```bash
go install github.com/theaiteam-dev/commandspec@latest
commandspec validate --schema ./openapi.yaml
commandspec update --schema ./openapi.yaml --name paprika --output ./paprika
```

CommandSpec currently generates Paprika 4 commands against the v2 base URL;
`paprika/cmd/cookbooks.go` and `paprika/cmd/v3_read.go` contain the v3-aware commands. Follow the
post-generation fixes in [`AGENTS.md`](./AGENTS.md) after updating the CLI.
