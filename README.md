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

paprika categories listCategories        # all recipe categories

paprika grocerylists listGroceryLists    # all grocery lists
paprika groceries listGroceryItems       # all grocery items across all lists
paprika groceries createGroceryItems     # add or update grocery items (gzip multipart)

paprika meals listMealPlans              # full meal calendar
paprika meals createMealPlans            # add or update meal plan entries (gzip multipart)

paprika pantry listPantryItems           # pantry inventory

paprika status getSyncStatus             # change counters for all resource types
```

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
| `get_recipe(uid)` | Get full recipe details by UID |
| `list_categories` | List all recipe categories |
| `list_grocery_lists` | List all grocery lists |
| `list_grocery_items(list_uid, include_checked?)` | List grocery items for a specific list |
| `list_meal_plans(start_date?, end_date?)` | List meal plan entries, optionally filtered by date |
| `get_meals_for_date(date)` | Get meal plan entries for a specific date |
| `add_grocery_item(list_uid, name, ...)` | Add a grocery item to a specific list |
| `delete_grocery_item(item_uid)` | Delete a grocery item (soft delete — sets `purchased`) |
| `upsert_recipe(name, ..., uid?, in_trash?, photo_url?, photo_base64?, photo_mime_type?, generate_image?)` | Create or update a recipe, optionally with a photo; `in_trash=True` soft-deletes |
| `delete_recipe(uid, confirm)` | Move a recipe to the trash (preview without `confirm`, then `confirm=true`) |
| `set_recipe_image(uid, image_url? \| image_base64?+mime_type?)` | Put your own JPEG/PNG on a recipe, by URL or inline base64 |
| `regenerate_recipe_image(uid, custom_instructions?)` | Replace the photo with AI food photography (needs a Replicate token) |
| `browse_recipes(limit?, offset?, sort_by?, sort_order?, filter_query?, include_fields?, exclude_fields?)` | Page through full recipe objects with sorting and text filtering |
| `search_recipes(query, search_fields?)` | Find recipes by text in name, ingredients or description |
| `filter_recipes_by_ingredient(ingredients, match_mode?)` | Recipes using all (or any) of the given ingredients |
| `filter_recipes_by_time(max_prep_time?, max_cook_time?, max_total_time?)` | Recipes that fit a time budget in minutes |
| `create_meal_plans(meals)` | Create, update, or soft-delete meal plan entries |

### Recipe photos

Three ways to put a picture on a recipe, in order of preference:

1. **A URL.** `upsert_recipe(..., photo_url="https://...")` or `set_recipe_image(uid, image_url="https://...")`. The server downloads the file itself, so the image never has to pass through the agent's context. Must be a public http(s) link straight to a JPEG or PNG.
2. **Inline base64.** `photo_base64` + `photo_mime_type` on `upsert_recipe`, or `image_base64` + `mime_type` on `set_recipe_image`. Fine for small images; a `data:` URL prefix is tolerated.
3. **AI generated.** `upsert_recipe(..., generate_image=True)` or `regenerate_recipe_image(uid)`. Needs a [Replicate](https://replicate.com) API token and the optional dependency: `pip install -e '.[ai]'`. Set `REPLICATE_API_TOKEN` in the environment or add to `config.toml`:

   ```toml
   [replicate]
   api_token = "r8_..."
   ```

Only JPEG and PNG are accepted; the bytes are checked, not just the declared type. A supplied photo always wins over `generate_image`. Leaving all photo arguments off `upsert_recipe` keeps whatever photo the recipe already has.

### Recipe cache

`browse_recipes`, `search_recipes` and the two filter tools need every recipe, and Paprika only serves recipes one at a time. They read from `~/Library/Application Support/paprika-mcp/recipes_cache.json`, which is refreshed on every call by comparing the `{uid, hash}` list against what is cached and fetching only the recipes that changed. The first call on a fresh install fetches everything (about half a second per recipe because of the request pacing); after that a call is normally a single list request. Delete the file to force a full refetch.

### Importing photographed recipes (agent skill)

[`skills/paprika-recipe-import/SKILL.md`](./skills/paprika-recipe-import/SKILL.md) is a step-by-step procedure for an AI agent that turns photos of recipe cards, cookbook pages and handwritten notes into finished Paprika recipes. It came out of importing a box of family recipes through this server and covers the things that go wrong when you just say "add these": pages of one recipe getting split into several, handwritten changes being ignored in favour of the printed text, nutrition ending up in Notes, duplicates, and photos that are only vaguely related to the dish.

What the agent does with it:

1. Groups the photos into recipes (several images are often one recipe).
2. Transcribes faithfully, then applies handwritten family changes on top of the printed text.
3. Puts nutrition per serving in the `nutritional_info` field, estimating and labelling it when the source has none.
4. Checks with `search_recipes` before creating anything, and updates an existing recipe with `upsert_recipe(uid=...)` when a later page belongs to it.
5. Finds a photo of the actual dish and attaches it by URL (`photo_url`, or `set_recipe_image` for fixes), so the image never passes through the chat.
6. Reports what is still missing instead of inventing it.

To use it:

- **Claude Code / Codex / any client that loads skills:** copy or symlink the `skills/paprika-recipe-import` folder into the client's skills directory (for Claude Code, `~/.claude/skills/`). Then attach the recipe photos and say something like "import these into Paprika".
- **ChatGPT or another chat client without skills:** paste the body of `SKILL.md` into the project or custom instructions alongside the connector, or paste it at the top of the conversation before the photos.
- Either way the client needs this MCP server connected. The skill's tool table at the top maps each step to the tool it uses.

### Config & Logs

- Config: `~/Library/Application Support/paprika-mcp/config.toml`
- Token cache: `~/Library/Application Support/paprika-mcp/.paprika_token.json`
- Stdout log: `~/Library/Logs/paprika-mcp.out.log`
- Stderr log: `~/Library/Logs/paprika-mcp.err.log`

### Notes

- Write tools: `add_grocery_item`, `delete_grocery_item`, `upsert_recipe`, `delete_recipe`, `set_recipe_image`, `regenerate_recipe_image`, `create_meal_plans`. Each write is read back from the API before returning, so a successful response is a verified write
- Paprika has no true delete endpoints — deletes are soft: `purchased=true` (groceries), `in_trash=true` (recipes), `deleted=true` (meal plans)
- The Paprika API is unofficial and undocumented; see [`API_REFERENCE.md`](./API_REFERENCE.md) for details
- Tokens are cached on disk and refreshed automatically on 401
- All API traffic is paced client-side (min 0.5s between requests, shared across the whole process) with `Retry-After`-aware backoff on 429/5xx — the Paprika API is unofficial and publishes no rate limits
- `scripts/smoke_test_writes.py` exercises every write tool against the live account and cleans up after itself: `.venv/bin/python scripts/smoke_test_writes.py`
- Unit tests run against a fake Paprika API and need no credentials: `pip install -e '.[dev]' && pytest`

---

## OpenAPI Spec

`openapi.yaml` is the authoritative machine-readable definition of the Paprika API. It covers authentication, recipes, categories, grocery lists and items, meal plans, pantry, and sync status.

Use it with any OpenAPI-compatible tooling — code generators, HTTP clients, documentation renderers, or to regenerate the CLI:

```bash
go install github.com/theaiteam-dev/commandspec@latest
commandspec validate --schema ./openapi.yaml
commandspec init --schema ./openapi.yaml --name paprika --output-dir ./paprika
```
