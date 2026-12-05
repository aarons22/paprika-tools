# Paprika & Skylight API Reference

This document contains real API request/response examples for both Paprika Recipe Manager and Skylight Calendar APIs. This serves as the authoritative reference for API structure and prevents dependency on code comments.

For high-level implementation patterns and sync logic, refer to `./CLAUDE.md`.

---

## Critical API Discoveries

### Paprika Key Findings
- **V1 Authentication Required**: V2 can trigger "Unrecognized client" errors
- **HTTP Basic Auth + Form Data**: Unique authentication pattern
- **Gzip Response Handling**: Some responses compressed, some not
- **No True Deletion**: Only soft delete via `purchased=True` (groceries) or `in_trash=True` (recipes)
- **Client UUID Generation**: Generate UUID4 identifiers for new items; cookbook UIDs are lowercase in the verified Paprika 4 payload
- **Two-Step Recipe Fetch**: List endpoint returns only `{uid, hash}` pairs; must fetch each recipe individually
- **Hash-Based Change Detection**: Compare recipe hashes to detect changes without downloading full data
- **Paprika 4 Cookbooks**: Recipes include `cookbook_uid`; cookbook sync uses `/v3/sync/cookbooks/`

### Skylight Key Findings
- **Individual Deletion Broken**: Standard REST DELETE /items/{id} non-functional
- **Bulk Destroy Works**: Only `/list_items/bulk_destroy` endpoint functional for deletion
- **JSON:API Format**: All requests/responses follow JSON:API specification
- **Base64 Token Format**: Must encode as `base64(user_id:auth_token)`
- **Frame-Scoped Operations**: All operations require correct frame_id

---

## MCP Tooling (Paprika)

These tools are intentionally curated for agent workflows and are not a 1:1 mapping
to the underlying API.

**Read helpers:**
- `get_meals_for_date(date)` - Return meal plan entries for a specific `YYYY-MM-DD` date with `meal_type_name` added.
- `list_menus()` - Return all reusable saved menus.
- `list_cookbooks()` - Return cookbook UIDs, names, and default status.
- `list_cookbook_recipes(cookbook_uid, category?, name_query?, include_trash?, limit?, offset?)` - Browse a hash-aware local summary index; first call fetches every recipe detail.
- `list_pantry_locations()` and `list_pantry_items(location_uid?, include_out_of_stock?)` - Browse pantry locations and items.
- `list_saved_searches()` - Return saved advanced searches as raw records.
- `list_menu_items(menu_uid?)` - Return saved-menu items, optionally filtered by menu UID.

**Writes (limited):**
- `create_recipe(name, ingredients?, directions?, description?, notes?, servings?, prep_time?, cook_time?, categories?, cookbook_uid?, source?, source_url?)`
  - Creates a full recipe record with defaults for omitted fields and returns its UID and submitted record. Ingredients and directions are newline-separated strings. Omit `cookbook_uid` for the default cookbook.
- `update_recipe(uid, changes)`
  - Fetches the current full recipe, applies only editable fields in `changes`, generates a new hash, and posts the full record. Identity, hash, creation time and photo metadata cannot be overwritten through `changes` (use `set_recipe_photo` for photos); omitted fields stay as they were. `in_trash: true` soft-deletes a recipe.
- `set_recipe_photo(uid, image_url?, image_base64?, file_path?)`
  - Makes the image the recipe's main photo the way the app does (see "Upload Recipe Photo"): the full image, re-encoded as an upright RGB JPEG at most 2048px a side, is added to the recipe's gallery, and the recipe gets a 280px center-cropped square thumbnail with `photo_large` pointing at the gallery file. Existing gallery photos are kept; a gallery photo with the same hash is reused, so retrying after a timeout does not add duplicates. Give exactly one source: a public http(s) URL, base64 data (a `data:` URL prefix is accepted), or a local file path. Inputs are limited to 20 MB; URLs that resolve to non-public addresses (loopback, private, link-local) are refused, including after redirects.
- `add_grocery_item(list_uid, name, quantity?, instruction?, purchased?, ingredient?, order_flag?, separate?, recipe_uid?)`
  - `list_uid` is required.
  - `ingredient` defaults to `name.lower()` when omitted.
  - `aisle` is always sent as an empty string to allow Paprika auto-assignment.
- `create_menu(name, days, notes?, order_flag?)`
- `create_cookbook(name, order_flag?)`
- `save_saved_search(name, rules, sort_order?, order_flag?, uid?)`
- `add_menu_item(menu_uid, name, day, recipe_uid?, order_flag?, type_uid?, scale?, is_ingredient?)`
- `add_pantry_items(items, location_name?)` and `remove_pantry_items(names, location_name?, out_of_stock_only?)` - Same behavior as the remote tools below.

**Core read tools:**
- `get_sync_status`, `list_recipes`, `list_cookbook_recipes`, `get_recipe`, `list_cookbooks`, `list_categories(cookbook_uid?)`, `list_pantry_locations`, `list_pantry_items`, `list_saved_searches`, `list_grocery_lists`, `list_grocery_items`, `list_meal_plans`, `list_menus`, `list_menu_items`

**Remote server (`paprika_mcp/remote.py`):**
- Hosted variant for claude.ai connectors. Its tools are task-shaped (implemented in `paprika_mcp/tasks.py`) rather than one per endpoint:
  - `create_recipe(...)` and `update_recipe(uid, changes)`: same full-record creation and selective update behavior as the local MCP server. Creation accepts `name`, `ingredients`, `directions`, `description`, `notes`, `servings`, `prep_time`, `cook_time`, `categories`, `cookbook_uid`, `source`, and `source_url`; only `name` is required. `get_recipe(uid)` reads a write immediately; hosted `find_recipes` can lag until the next index sync.
  - `set_recipe_photo(uid, image_url?, image_base64?)`: same as the local tool, without `file_path`.
  - `list_cookbooks()`, `create_cookbook(name, order_flag=0)`, and `list_categories(cookbook_uid?)`: expose cookbook management and category browsing. The default cookbook's categories have a null `cookbook_uid` in Paprika's sync response.
  - `list_saved_searches()` and `save_saved_search(name, rules, sort_order=0, order_flag=0, uid?)`: inspect, create and update saved searches. Pass an existing UID to update; `rules` needs `match` (`all` or `any`) and `nodes` (list).
  - `list_menus()`, `list_menu_items(menu_uid?)`, `create_menu(name, days, notes="", order_flag=0)`, and `add_menu_item(menu_uid, name, day, recipe_uid?, order_flag=0, type_uid="", scale?, is_ingredient=false)`: browse and build reusable saved menus. Menu item day is one-based.
  - `get_week_plan(start_date?, days=7)`: meals grouped by day in breakfast/lunch/dinner/snack order, with empty days and soft-deleted meals left out. `start_date` defaults to the server's UTC date, so callers should pass the user's local date. Unknown numeric meal types show as `Other`.
  - `find_recipes(query?, ingredients?, category?, cookbook?, favorites_only?, limit=20)`: searches the per-user summary index without waiting for indexing. With durable indexing configured, OAuth code exchange starts a Cloudflare Workflow, and every search reloads the encrypted KV checkpoint. The Workflow reads Paprika's `recipes` sync-status change counter. On a change, it lists `{uid, hash}` stubs, removes deleted recipes, fetches only new or changed details in paced batches of eight, and checkpoints each batch. A daily 03:00 UTC trigger runs this check independently of MCP requests and FastMCP hosted process lifetimes. If the counter is unchanged, the Workflow renews the index expiration without fetching recipes. While recipes remain, the result carries a `note` with the indexed and pending counts. The index is encrypted with AES-GCM under a per-account key derived from `PAPRIKA_MCP_INDEX_SECRET` and stored for 90 days after its last successful sync. Without the Workflow configuration, the request-triggered in-process indexer is used. Query words must all appear in the name; every `ingredients` term must appear in ingredient text. `category` and `cookbook` match names case-insensitively; trashed recipes are excluded. Results rank names starting with the query first, then by rating.
  - `find_recipes_using(ingredients, exclude_recipe_uids?, limit=10)`: read-only search for recipes using **any** named ingredient. Matches whole ingredient phrases with simple singular/plural handling and returns `ingredients`, `total_matches`, and `recipes` with `uid`, `name`, `matched_ingredients` (each with `ingredient` and `recipe_lines`), and `reason`. Excluded recipe UIDs and trashed recipes are omitted. Ranks more matched ingredients first, then rating and name. `limit` is 1–50.
  - `find_recipes_for_leftovers(recipe_uid, ingredients?, exclude_recipe_uids?, limit=5)`: read-only suggestions based on a chosen recipe. With no ingredient list, considers source ingredients except common staples and proteins; an explicit list must match the source recipe. Excludes the source recipe, favors a different dish type by comparing recipe names, and returns the same fields as `find_recipes_using` plus `source_recipe` and `leftover_estimate`. This is a heuristic: it does not know package sizes, portions remaining, purchase history, or expiry. Both suggestion tools use the same asynchronously built recipe index as `find_recipes`; a `note` indicates incomplete indexing. Use `get_week_plan` to supply already planned UIDs in `exclude_recipe_uids`.
  - `add_recipe_to_grocery_list(uid, list_name?, exclude?, skip_pantry_items=false)`: parses each ingredient line into quantity, name and note (the text after the first comma becomes `instruction`). Section headers ending in `:` are skipped. Items set `recipe_uid` and `recipe` so Paprika shows them under the recipe. It skips lines matching an `exclude` term and names already unchecked on the list. In-stock pantry items (word-boundary match) are added and reported, or skipped with `skip_pantry_items`. One batched POST.
  - `delete_my_stored_data()`: stops an active durable Workflow and deletes the caller’s encrypted KV index, encrypted Paprika token, sync counter, and in-memory index. With in-process indexing it stops the in-process worker. A new OAuth connection starts a new durable job.
  - When KV is configured, `/login` shows a storage disclosure and requires a `consent=yes` checkbox before calling Paprika. The server's MCP `instructions` carry the same disclosure.
  - `get_recipe(uid)`: a readable view. `ingredients` and `directions` are split into lists, and hashes, photo fields and empty fields are dropped. `categories` are shown as names. `cookbook` is the cookbook name (a null `cookbook_uid` means the default cookbook), `favorite` is `on_favorites`, and `nutrition` is `nutritional_info` split into lines. `rating` is omitted when it is 0 (unrated).
  - `list_grocery_items(list_name?, include_checked=false)`: items grouped by aisle (`Other` when no aisle is assigned).
  - `add_grocery_items(items, list_name?)`: one batched POST. Items whose name is already on the list unchecked are skipped, `ingredient` is the lowercased name, and `aisle` is left empty for Paprika to assign.
  - `list_pantry_items(location_name?, include_out_of_stock=false)`: items grouped by location name. A null `location_uid` counts as the default location.
  - `add_pantry_items(items, location_name?)`: each item is `{name, quantity?, note?, expiration_date? (YYYY-MM-DD)}`. One batched POST to `/v3/sync/pantry/`. New items get an uppercase UUID, today's `purchase_date`, and an empty aisle. A name already in stock in that location is skipped (`already_in_pantry`); one that is out of stock is re-POSTed with `in_stock: true` and any new quantity, note or expiration (`restocked`). Omitting the location uses the default location.
  - `remove_pantry_items(names, location_name?, out_of_stock_only=false)`: matches whole ingredient names case-insensitively and re-POSTs each match with `deleted: true` (a hard delete; the item disappears from GET), or with `in_stock: false` when `out_of_stock_only` is set. Without a location, every location is searched, and a name found in more than one location is left alone and reported in `ambiguous`.
  - Pantry location names resolve like grocery list names.
  - `check_off_grocery_items(names, list_name?, checked=true)`: re-POSTs the full records with `purchased` flipped (checking off is Paprika's soft delete). Matching is case-insensitive on the whole name, and every matching item is updated.
  - List names resolve case-insensitively: an exact match first, then a unique partial match. Omitting the name uses the default list. An unknown or ambiguous name returns the available list names.
- Auth is per user. The server is its own OAuth 2.1 authorization server: dynamic client registration, PKCE, and a `/login` page that calls `POST /v1/account/login/` and discards the password. The resulting Paprika token is sealed into access and refresh tokens. When durable indexing is configured, successful authorization-code exchange sends a signed, AES-GCM-sealed Paprika token to the Cloudflare index Worker. The Worker keeps it encrypted in R2 for daily sync checks. It stops using the copy 90 days after connection and removes it in the next daily cleanup, unless `delete_my_stored_data` removes it earlier. Scheduled checks do not renew its lifetime; reconnecting does. The Worker uses a separate `PAPRIKA_MCP_INDEX_SECRET` rather than the OAuth secret. The login page discloses this and requires consent.
- A rejected Paprika token surfaces as "reconnect the Paprika connector" instead of re-authenticating.
- `/login` attempts are rate limited in memory with 15-minute sliding windows: 10 per client IP, 5 failed attempts per email, and 120 overall. A blocked attempt returns HTTP 429 and never reaches Paprika.

**CLI update helper:**
- `paprika-mcp update` pulls the latest git changes, reinstalls the package, and restarts the LaunchAgent if installed.

---

## Paprika Recipe Manager API

### Base URL
- **Production**: `https://www.paprikaapp.com/api`
- **Authentication**: Bearer token (obtained via login)

### Authentication

#### Login (V1 - Recommended)
**Request:**
```http
POST /v1/account/login/
Authorization: Basic <base64(email:password)>
Content-Type: application/x-www-form-urlencoded

email=user@example.com&password=userpassword
```

**Response:**
```json
{
  "result": {
    "token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."
  }
}
```

**Usage:**
- Use HTTP Basic Auth + form data
- More stable than V2, avoids "Unrecognized client" errors
- Token cached to `~/Library/Application Support/paprika-mcp/.paprika_token.json` with 600 permissions

---

### Grocery Lists

#### Get All Grocery Lists
**Request:**
```http
GET /v2/sync/grocerylists/
Authorization: Bearer <token>
```

**Response:**
```json
{
  "result": [
    {
      "uid": "A35D5BB9-3EB3-4DE0-A883-CD786E8564FB",
      "name": "Test List",
      "order_flag": 13,
      "is_default": false,
      "reminders_list": "Test List"
    },
    {
      "uid": "9E12FCF54A89FC52EA8E1C5DA1BDA62A6617ED8BDC2AEB6F291B93C7A399F6F6",
      "name": "My Grocery List",
      "order_flag": 0,
      "is_default": true,
      "reminders_list": "Paprika"
    }
  ]
}
```

#### Get All Grocery Items
**Request:**
```http
GET /v2/sync/groceries/
Authorization: Bearer <token>
```

**Response:**
```json
{
  "result": [
    {
      "uid": "61DFC31A-BCBF-4912-81E3-EEF8B061DFE2",
      "recipe_uid": null,
      "name": "flour",
      "order_flag": 231,
      "purchased": true,
      "aisle": "Baking Goods",
      "ingredient": "flour",
      "recipe": null,
      "instruction": "",
      "quantity": "",
      "separate": false,
      "aisle_uid": "12304D0F1A64F772E413322BD03445ADD546F7528D9628F999DBEE3B7C7819B7",
      "list_uid": "A25907D8-06EE-44AD-A4C7-9E50EE2B4D2C-26639-0000075C3E316007"
    }
  ]
}
```

**Key Fields:**
- `uid`: Item unique ID (client-generated UUID4, uppercase)
- `name`: Item display name
- `purchased`: Boolean - checked/purchased status
- `aisle`: Auto-assigned by Paprika based on `ingredient`
- `ingredient`: Lowercase version of item name
- `list_uid`: **Required** - specifies which grocery list item belongs to

**Tooling Note:**
- The MCP tool `list_grocery_items` requires `list_uid` and filters by list; set `include_checked=true` to include purchased items.
- The MCP tool `add_grocery_item` requires `list_uid`; when `ingredient` is omitted it defaults to `name.lower()` and `aisle` is left empty for auto-assignment.

#### Create/Update Grocery Items
**Request:**
```http
POST /v2/sync/groceries/
Authorization: Bearer <token>
Content-Type: multipart/form-data

data: <gzip-compressed JSON array>
```

**Request Data (before gzip compression):**
```json
[
  {
    "uid": "NEW-ITEM-UUID-HERE",
    "recipe_uid": null,
    "name": "Milk",
    "order_flag": 0,
    "purchased": false,
    "aisle": "",
    "ingredient": "milk",
    "recipe": null,
    "instruction": "",
    "quantity": "",
    "separate": false,
    "list_uid": "YOUR-LIST-UID-HERE"
  }
]
```

**Response:**
```json
{
  "result": true
}
```

**Critical Requirements:**
1. Data must be gzip-compressed JSON **array** (not object)
2. Send as multipart/form-data with field name `data`
3. Client must generate UUID for new items
4. Must specify `list_uid` to target correct list
5. Leave `aisle` empty - Paprika auto-assigns

#### Delete Grocery Items
**Request:**
```http
DELETE /v2/sync/groceries/{uid}
Authorization: Bearer <token>
```

**Response:**
```http
404 Not Found
```

**Note:** True deletion NOT supported. Use soft delete by setting `purchased: true`.

---

### Meal Plans

#### Get All Meal Plans
**Request:**
```http
GET /v2/sync/meals/
Authorization: Bearer <token>
```

**Response:**
```json
{
  "result": [
    {
      "uid": "DA523295-931A-4A56-93C5-4A9B0A672C45",
      "recipe_uid": "07975578-DE1A-42AB-B184-6E8FCB9AB753",
      "date": "2026-02-01 00:00:00",
      "type": 0,
      "name": "Jordan Marsh's Blueberry Muffins",
      "order_flag": 2,
      "type_uid": "913D33C7FD39DB8C8C4514669B011F617D911345592CC77B309B812667959720",
      "scale": null,
      "is_ingredient": false
    },
    {
      "uid": "048DE1ED-BE02-4D76-BBFE-D6F1A6D0A327",
      "recipe_uid": "081835AE-B714-4A3D-97B3-81764AA96706",
      "date": "2026-02-01 00:00:00",
      "type": 1,
      "name": "Golden Get Well Soup",
      "order_flag": 1,
      "type_uid": "74B7DE10D8791D7B501CB5DC41365994F2CC80227B7CE5CB2548E24AF26DC939",
      "scale": null,
      "is_ingredient": false
    },
    {
      "uid": "8F5ECCFF-02DC-4DAB-9C20-22B8AB5D3444",
      "recipe_uid": "790369BB-A019-4148-B0CB-4D08C62F20D3",
      "date": "2026-02-02 00:00:00",
      "type": 2,
      "name": "Roasted Salmon with Marinated Olives and Potato Chips",
      "order_flag": 1,
      "type_uid": "216713D08860CFA0D9787EA5C6CEBC8A8F5B73777F91C904853AC234BB9DF642",
      "scale": null,
      "is_ingredient": false
    },
    {
      "uid": "TEST-SNACK",
      "recipe_uid": null,
      "date": "2026-02-01 00:00:00",
      "type": 3,
      "name": "Mixed Nuts",
      "order_flag": 0,
      "type_uid": "SNACK-TYPE-UID",
      "scale": null,
      "is_ingredient": false
    }
  ]
}
```

**Key Fields:**
- `uid`: Meal unique ID
- `recipe_uid`: Reference to recipe (null for text-only meals)
- `date`: Meal date in "YYYY-MM-DD HH:MM:SS" format
- `type`: **Numeric meal type** (see mapping table below)
- `name`: Meal display name
- `type_uid`: Meal category identifier
- `order_flag`: Display order within same type/date

**Meal Type Mapping:**
| Numeric Type | Meal Type | Description |
|-------------|-----------|-------------|
| 0           | breakfast | Morning meals |
| 1           | lunch     | Midday meals |
| 2           | dinner    | Evening meals |
| 3           | snack     | Snacks/appetizers |

#### Create/Update Meal Plan Entries
**Request:**
```http
POST /v2/sync/meals/
Authorization: Bearer <token>
Content-Type: multipart/form-data

data: <gzip-compressed JSON array>
```

**Request Data (before gzip compression):**
```json
[
  {
    "uid": "E22C871B-35AA-46E3-97AC-40ABCADFACDE",
    "recipe_uid": "000B8FB8-1F7E-4E5B-9391-3547E2BFE45F-60797-00000EB1DC229E2E",
    "date": "2026-07-05 00:00:00",
    "type": 2,
    "name": "Slow Cooker Cinnamon Applesauce",
    "order_flag": 0,
    "type_uid": "",
    "scale": null,
    "is_ingredient": false,
    "deleted": false
  }
]
```

**Response:**
```json
{ "result": true }
```

**Notes (verified live 2026-06-29 against a real account):**
1. Data must be gzip-compressed JSON **array** (not a bare object), like groceries.
2. Send as `multipart/form-data` with field name `data`.
3. Client must generate a **UUID4 (uppercase)** for each new entry.
4. **There is no per-uid endpoint.** `POST /v2/sync/meals/{uid}/` returns `404 Not found.` — always POST the array to `/v2/sync/meals/`.
5. `date` uses `"YYYY-MM-DD HH:MM:SS"`; `type` is 0=Breakfast, 1=Lunch, 2=Dinner, 3=Snack.
6. Set `recipe_uid` to link a recipe, or `null` for a text-only meal.

**Soft Delete:** Set `deleted: true` on the entry and POST the array again.

**`type_uid`:** Paprika's apps set `type_uid` to the meal type's UID from `/mealtypes/` (below); older entries may have `null`. The MCP servers' `plan_meals` sets both `type` (the meal type's `original_type`, or 0 for a custom type without one) and `type_uid`, and treats an entry with a null `type_uid` as belonging to the built-in type matching its `type`.

#### Get Meal Types
**Request:**
```http
GET /v2/sync/mealtypes/
Authorization: Bearer <token>
```
`/v3/sync/mealtypes/` returns the same data.

**Response:**
```json
{
  "result": [
    {
      "uid": "216713D08860CFA0D9787EA5C6CEBC8A8F5B73777F91C904853AC234BB9DF642",
      "name": "Dinner",
      "order_flag": 2,
      "color": "#2161C9",
      "export_all_day": false,
      "export_time": 64800,
      "original_type": 2
    },
    {
      "uid": "CAE5ADDAAB3EAE7D474EC14086EB0429CAE123F3E5865BDF4879183A7D444BE1",
      "name": "Snacks",
      "order_flag": 3,
      "color": "#711D75",
      "export_all_day": true,
      "export_time": 0,
      "original_type": 3
    }
  ]
}
```

**Key Fields (verified live 2026-12-04):**
- `uid`: Referenced by a meal entry's `type_uid`
- `name`: Display name; the built-in snack type is named "Snacks"
- `original_type`: The numeric `type` (0-3) of a built-in meal type
- `export_time`: Seconds after midnight used when exporting to a calendar; `export_all_day` exports as an all-day event

---

### Reusable Saved Menus

Saved menus are reusable, multi-day collections separate from dated meal-plan
entries. Fetch menus and menu items independently, then join them using
`MenuItem.menu_uid = Menu.uid`.

#### Get All Menus

```http
GET /v2/sync/menus/
Authorization: Bearer <token>
```

```json
{
  "result": [
    {
      "uid": "1932CE67-13FD-4147-9AB1-1266026182A4",
      "name": "Weeknight Dinners",
      "notes": "",
      "days": 5,
      "order_flag": 8
    }
  ]
}
```

#### Get All Menu Items

```http
GET /v2/sync/menuitems/
Authorization: Bearer <token>
```

```json
{
  "result": [
    {
      "uid": "A2EC7925-1CFD-4150-9C32-49124F5395E2",
      "menu_uid": "1932CE67-13FD-4147-9AB1-1266026182A4",
      "recipe_uid": "07975578-DE1A-42AB-B184-6E8FCB9AB753",
      "name": "Grilled Chicken",
      "day": 1,
      "order_flag": 0,
      "type_uid": "216713D08860CFA0D9787EA5C6CEBC8A8F5B73777F91C904853AC234BB9DF642",
      "scale": null,
      "is_ingredient": false
    }
  ]
}
```

`recipe_uid` may be null for text-only entries. `day` is one-based.

#### Create or Update Menus

```http
POST /v2/sync/menus/
Authorization: Bearer <token>
Content-Type: multipart/form-data

data: <gzip-compressed JSON array>
```

```json
[
  {
    "uid": "CLIENT-GENERATED-UPPERCASE-UUID",
    "name": "Weeknight Dinners",
    "notes": "",
    "days": 5,
    "order_flag": 0,
    "deleted": false
  }
]
```

#### Create or Update Menu Items

```http
POST /v2/sync/menuitems/
Authorization: Bearer <token>
Content-Type: multipart/form-data

data: <gzip-compressed JSON array>
```

```json
[
  {
    "uid": "CLIENT-GENERATED-UPPERCASE-UUID",
    "menu_uid": "CONTAINING-MENU-UID",
    "recipe_uid": "RECIPE-UID-OR-NULL",
    "name": "Grilled Chicken",
    "day": 1,
    "order_flag": 0,
    "type_uid": "MEAL-TYPE-UID-OR-EMPTY-STRING",
    "scale": null,
    "is_ingredient": false,
    "deleted": false
  }
]
```

**Notes (verified live 2026-09-08 against a real account):**

1. Both list endpoints return JSON arrays under `result`.
2. Both write endpoints accept gzip-compressed JSON arrays in multipart field `data`.
3. Generate uppercase UUID4 identifiers for new menus and items.
4. A menu item references its parent through `menu_uid` and may optionally reference a recipe through `recipe_uid`.
5. The `menus` and `menuitems` values returned by `/status/` are change counters, not record counts.

---

### Cookbooks (Paprika 4)

Cookbooks are separate from recipe categories. The recipe detail response has a
nullable `cookbook_uid` linking to a cookbook's `uid`. Recipes shown in the
default **My Cookbook** were observed with `cookbook_uid: null`, so clients
should not assume every recipe has an explicit cookbook UID.
Each cookbook has its own recipes and category hierarchy. The same category
name may exist separately in more than one cookbook. When moving a recipe,
Paprika can copy missing categories into the destination cookbook or move the
recipe without those categories.

#### List Cookbooks

```http
GET /v3/sync/cookbooks/
Authorization: Bearer <token>
```

The response has a `result` array. A live default cookbook contained `uid`,
`name`, `order_flag`, `is_default`, `shared_uid`, `owner_uid`, `shared_name`, and
`created`. The three sharing fields were null for the default cookbook.

#### Create a Cookbook

```http
POST /v3/sync/cookbooks/
Authorization: Bearer <token>
Content-Type: multipart/form-data

data: <gzip-compressed JSON array>
```

The `create_cookbook` MCP tool and `paprika cookbooks createCookbook <name>`
command generate a lowercase UUID4 and send a non-default cookbook object
with a UTC creation timestamp:

```json
[{"uid":"client-generated-lowercase-uuid","name":"Weeknight Favorites","order_flag":0,"is_default":false,"shared_uid":null,"owner_uid":null,"shared_name":null,"created":"2026-11-09 18:30:00"}]
```

Verified live on 2026-11-09: a non-empty payload with these fields returned
`{"result": true}` and the cookbook appeared in a subsequent GET. A recipe
created with that cookbook's UID in `cookbook_uid` also read back with the
same association.

### Recipes

The recipe API uses a two-step sync pattern: a lightweight list endpoint returns `{uid, hash}` pairs for change detection, and individual recipe details must be fetched one at a time.

**Sources:** [Matt Steele's Paprika API Gist](https://gist.github.com/mattdsteele/7386ec363badfdeaad05a418b9a1f30a), [paprika-recipes Python library](https://github.com/coddingtonbear/paprika-recipes), [paprika-rs Rust client](https://github.com/Syfaro/paprika-rs)

#### List All Recipes (Lightweight)
**Request:**
```http
GET /v2/sync/recipes/
Authorization: Bearer <token>
```

**Response:**
```json
{
  "result": [
    {
      "uid": "07975578-DE1A-42AB-B184-6E8FCB9AB753",
      "hash": "a1b2c3d4e5f67890abcdef1234567890abcdef1234567890abcdef1234567890"
    },
    {
      "uid": "081835AE-B714-4A3D-97B3-81764AA96706",
      "hash": "f6e5d4c3b2a1098765fedcba0987654321fedcba0987654321fedcba09876543"
    }
  ]
}
```

**Key Points:**
- Returns ONLY `uid` and `hash` pairs — NOT full recipe data
- Designed for efficient change detection: compare `hash` against cached values
- Must fetch individual recipes via `/sync/recipe/{uid}/` for full details
- V1 endpoint (`/v1/sync/recipes/`) also works with Basic Auth

#### Get Single Recipe (Full Details)
**Request:**
```http
GET /v2/sync/recipe/{uid}/
Authorization: Bearer <token>
```

**Response:**
```json
{
  "result": {
    "uid": "07975578-DE1A-42AB-B184-6E8FCB9AB753",
    "name": "Jordan Marsh's Blueberry Muffins",
    "ingredients": "2 cups flour\n1/2 cup sugar\n2 tsp baking powder\n1/2 tsp salt\n1/3 cup butter\n1 egg\n1 cup milk\n1.5 cups blueberries",
    "directions": "1. Preheat oven to 375F.\n2. Mix dry ingredients.\n3. Cut in butter.\n4. Beat egg with milk, add to dry mix.\n5. Fold in blueberries.\n6. Fill muffin cups 2/3 full.\n7. Bake 25 minutes.",
    "description": "Classic blueberry muffin recipe from the Jordan Marsh department store",
    "notes": "Best with fresh blueberries. Can substitute frozen (don't thaw).",
    "nutritional_info": "",
    "servings": "12 muffins",
    "difficulty": "",
    "prep_time": "15 min",
    "cook_time": "25 min",
    "total_time": "40 min",
    "rating": 5,
    "categories": ["Breakfast", "Baking"],
    "cookbook_uid": null,
    "source": "New York Times",
    "source_url": "https://cooking.nytimes.com/recipes/...",
    "image_url": "",
    "photo": "photo_filename.jpg",
    "photo_hash": "abc123def456...",
    "photo_large": null,
    "photo_url": "https://uploads.paprikaapp.com/...",
    "hash": "a1b2c3d4e5f67890abcdef1234567890abcdef1234567890abcdef1234567890",
    "created": "2024-06-15 10:30:00",
    "on_favorites": true,
    "on_grocery_list": null,
    "in_trash": false,
    "is_pinned": false,
    "scale": null
  }
}
```

**Note:** The V1 endpoint (`/v1/sync/recipe/{uid}/`) also works with Basic Auth.

#### Recipe Object Fields

| Field | Type | Default | Description |
|---|---|---|---|
| `uid` | `string` | UUID4 (uppercase) | Unique recipe identifier |
| `name` | `string` | `""` | Recipe title |
| `ingredients` | `string` | `""` | Newline-separated ingredient list |
| `directions` | `string` | `""` | Step-by-step cooking instructions |
| `description` | `string` | `""` | Recipe summary or notes |
| `notes` | `string` | `""` | Additional notes |
| `nutritional_info` | `string` | `""` | Nutritional data |
| `servings` | `string` | `""` | Serving quantity (free text) |
| `servings_min`, `servings_max` | `number/null` | `null` | Paprika 4 numeric serving bounds for search and sorting |
| `difficulty` | `string` | `""` | Recipe complexity level |
| `prep_time` | `string` | `""` | Preparation duration |
| `prep_minutes` | `number/null` | `null` | Numeric preparation minutes |
| `cook_time` | `string` | `""` | Cooking duration |
| `cook_minutes` | `number/null` | `null` | Numeric cooking minutes |
| `total_time` | `string` | `""` | Total time |
| `total_minutes` | `number/null` | `null` | Numeric total minutes |
| `nutrition` | `unknown/null` | `null` | Structured Nutrition Facts; non-null shape not yet verified |
| `metadata_version` | `int/null` | `null` | Recipe metadata version; sampled recipes returned null |
| `rating` | `int` | `0` | Star rating (0=unrated, 1-5) |
| `categories` | `list[string]` | `[]` | Category names |
| `cookbook_uid` | `string/null` | `null` | UID of the containing cookbook; observed null for recipes in the default cookbook |
| `source` | `string` | `""` | Attribution / source name |
| `source_url` | `string` | `""` | Original recipe URL |
| `image_url` | `string` | `""` | External image URL |
| `photo` | `string` | `""` | Photo filename |
| `photo_hash` | `string` | `""` | SHA256 hash of photo file |
| `photo_large` | `string/null` | `null` | Large photo filename |
| `photo_url` | `string/null` | `null` | Server-hosted photo URL (read-only) |
| `hash` | `string` | SHA256(UUID4) | Change detection hash (64-char hex) |
| `created` | `string` | Current datetime | Creation timestamp (`YYYY-MM-DD HH:MM:SS`) |
| `on_favorites` | `bool` | `false` | Whether recipe is favorited |
| `on_grocery_list` | `string/null` | `null` | Grocery list reference (if ingredients added) |
| `in_trash` | `bool` | `false` | Soft deletion flag |
| `is_pinned` | `bool` | `false` | Quick access marker |
| `scale` | `string/null` | `null` | Serving size adjustment factor |

The new numeric and nutrition fields were present in 100 sampled live recipe
responses but all were null, so their non-null types remain to be verified.
`get_recipe` already returns these raw fields without transformation.

#### Create/Update Recipe
**Request:**
```http
POST /v2/sync/recipe/{uid}/
Authorization: Bearer <token>
Content-Type: multipart/form-data

data: <gzip-compressed JSON recipe object>
```

**Response:**
```json
{
  "result": true
}
```

**Critical Requirements:**
1. Data must be gzip-compressed JSON of the **full recipe object** (not partial)
2. Send as `multipart/form-data` with field name `data`
3. Client must generate UUID4 (uppercase) for new recipes
4. Must include ALL fields — empty strings for unused text fields, `false` for booleans, `0` for rating, `[]` for categories
   Preserve `cookbook_uid` when updating a Paprika 4 recipe so its cookbook assignment is retained.
5. Update the `hash` field whenever recipe content changes (any 64-char hex string works)
6. Do **NOT** use the bulk endpoint (`POST /v2/sync/recipes/`) for creating recipes — it returns 500 errors. Use the individual `/sync/recipe/{uid}/` endpoint instead

#### Upload Recipe Photo
The Paprika app stores a recipe's photo in two places, and both are needed for the app to show the gallery badge and open the full image on tap:

1. **Gallery photo** (full size) — a record in the photos resource:
   ```http
   POST /v2/sync/photo/{photo_uid}/
   Content-Type: multipart/form-data

   data: <gzip JSON {uid, filename: "<photo_uid>.jpg", recipe_uid, order_flag, name, hash}>
   photo_upload: <JPEG bytes>
   ```
   `name` is the 1-based position as a string (`"1"`), `order_flag` the 0-based position, and `hash` the uppercase hex SHA-256 of the JPEG. `GET /v2/sync/photos/` lists these records; `GET /v2/sync/photo/{uid}/` returns a signed `photo_url`.
2. **Recipe thumbnail** — a 280×280 square JPEG sent with the full recipe record:
   ```http
   POST /v2/sync/recipe/{uid}/
   Content-Type: multipart/form-data

   data: <gzip JSON recipe with photo, photo_hash, photo_large>
   photo_upload: <280x280 JPEG bytes>
   ```
   `photo` is a new `<UPPERCASE-UUID4>.jpg`, `photo_hash` the uppercase SHA-256 of the thumbnail, and `photo_large` the gallery photo's `filename`. Change the recipe `hash` as for any update.

Setting only `photo` (no gallery record, no `photo_large`) shows the image as a thumbnail that cannot be opened and has no gallery badge.

#### Delete Recipe (Soft Delete Only)
**Method:** Set `in_trash: true` on the recipe object and POST the update.

```http
POST /v2/sync/recipe/{uid}/
Authorization: Bearer <token>
Content-Type: multipart/form-data

data: <gzip-compressed JSON with in_trash=true>
```

**Note:** No true DELETE endpoint exists for recipes.

#### Recommended Sync Workflow

1. **GET `/v2/sync/recipes/`** → get list of `{uid, hash}` pairs
2. **Compare hashes** against locally cached values
3. **GET `/v2/sync/recipe/{uid}/`** for each recipe with a changed or new hash
4. **Cache** the full recipe data and hash locally for future comparison

This two-step approach minimizes bandwidth — most syncs only need the lightweight list, and full recipe data is only fetched when changes are detected.

#### Cookbook-Aware Browsing

The live `/v3/sync/recipes/` endpoint still returns only `{uid, hash}` pairs.
Adding `cookbook_uid` as a query parameter did not filter the result. The MCP
`list_cookbook_recipes` tool therefore keeps a local index at
`~/Library/Application Support/paprika-mcp/recipe_index.json`. On first use it
fetches every recipe detail to learn its cookbook, then refreshes only changed
hashes on later calls. It stores summary fields, not ingredients or directions.
The index file is written with mode 0600. The tool accepts a cookbook UID,
optional category and name filters, and `limit`/`offset` pagination. The first
build can take a while; HTTP 429 responses are retried, and successful results
are saved if a build must be retried.

---

### Sync Status

#### Get Sync Status
**Request:**
```http
GET /v2/sync/status/
Authorization: Bearer <token>
```

**Response:**
```json
{
  "result": {
    "recipes": 42,
    "cookbooks": 1,
    "categories": 5,
    "meals": 12,
    "groceries": 8,
    "groceryaisles": 15,
    "groceryingredients": 30,
    "grocerylists": 3,
    "mealtypes": 4,
    "menuitems": 0,
    "menus": 0,
    "pantry": 10,
    "pantrylocations": 1,
    "recipesearches": 0,
    "photos": 25,
    "bookmarks": 2
  }
}
```

**Key Points:**
- Values are **change counters** that increment on modifications, not total counts
- Useful for smart syncing: only fetch a resource type if its counter has changed since last check
- Compare against previously stored values to detect which types need re-syncing

---

### Pantry Locations and Items (Paprika 4)

```http
GET /v3/sync/pantrylocations/
GET /v3/sync/pantry/
Authorization: Bearer <token>
```

Live location records have `uid`, `name`, `order_flag`, and `is_default`.
Live pantry items have `uid`, `ingredient`, `quantity`, `aisle`, `aisle_uid`,
`location_uid`, `notes`, `purchase_date`, `expiration_date`, `has_expiration`,
and `in_stock`. Items in the default location were observed with
`location_uid: null`. The MCP location filter accepts the default location's
UID and maps it to those null values. The pantry item endpoint also works
under v2; pantry locations require v3.

Pantry items are written by POSTing a gzip-compressed JSON array of complete
records to `/v3/sync/pantry/` as multipart field `data` (verified live). New
items need a client-generated uppercase UUID and a `location_uid`. To delete,
POST the record with `deleted: true`; it then disappears from GET. Writes to
pantry locations were not tested.

### Saved Advanced Searches (Paprika 4)

```http
GET /v3/sync/recipesearches/
Authorization: Bearer <token>
```

The live endpoint returned objects with `uid`, `name`, `order_flag`,
`sort_order`, and `rules`. `rules` is a JSON **string** containing a tree with
`match` (`all` or `any`) and `nodes`. A name rule has this shape:

```json
{"match":"all","nodes":[{"type":"rule","rule":{"fields":["name"],"op":"contains","value":{"type":"text","text":"Test"}}}]}
```

To create or update, POST a gzip-compressed JSON **array** of saved-search
objects as multipart field `data` to `/v3/sync/recipesearches/`. A live create
returned `{"result": true}` and appeared in a subsequent GET. Reposting the
same UID also succeeded and read back unchanged. MCP takes a `rules` object
and serializes it; the CLI takes `--rules-file rules.json`. Pass `uid` (MCP) or
`--uid` (CLI) to update an existing search. Only the observed name and cookbook
rule forms are documented; copy other operators from app-created examples.

### Categories

#### List All Categories
**Request:**
```http
GET /v2/sync/categories/
Authorization: Bearer <token>
```

**Response:**
```json
{
  "result": [
    {
      "uid": "CAT-UID-1",
      "cookbook_uid": null,
      "name": "Breakfast",
      "order_flag": 0,
      "parent_uid": null
    },
    {
      "uid": "CAT-UID-2",
      "cookbook_uid": null,
      "name": "Baking",
      "order_flag": 1,
      "parent_uid": null
    }
  ]
}
```

**Note:** Recipe `categories` contains category names (strings), not UIDs.
Categories are scoped to their cookbook. Live default-cookbook categories had
`cookbook_uid: null`; categories in another cookbook use that cookbook's UID.
The MCP `list_categories(cookbook_uid?)` tool returns all categories when the
argument is omitted. Supplying a cookbook UID filters to that cookbook, including
the default cookbook even though its category rows have null `cookbook_uid`.

---

## Skylight Calendar API

### Base URL
- **Production**: `https://api.ourskylight.com/api`
- **Authentication**: Base64-encoded token (userId:userToken)

### Authentication

#### Login
**Request:**
```http
POST /sessions
Content-Type: application/json

{
  "user": {
    "email": "user@example.com",
    "password": "password"
  }
}
```

**Response:**
```json
{
  "user_id": 12345,
  "user_token": "abc123xyz789..."
}
```

**Usage:**
- Encode as Base64: `12345:abc123xyz789` → `MTIzNDU6YWJjMTIzeHl6Nzg5`
- Use in Authorization header: `Token token="MTIzNDU6YWJjMTIzeHl6Nzg5"`

#### Get Frames
**Request:**
```http
GET /frames
Authorization: Token token="<base64_token>"
```

**Response:**
```json
{
  "frames": [
    {
      "id": "frame123",
      "name": "Smith Family Frame"
    }
  ]
}
```

---

### Lists (Grocery Lists)

#### Get All Lists for Frame
**Request:**
```http
GET /frames/{frameId}/lists
Authorization: Token token="<base64_token>"
```

**Response (JSON:API format):**
```json
{
  "data": [
    {
      "id": "list456",
      "type": "lists",
      "attributes": {
        "name": "Grocery List",
        "created_at": "2024-01-15T10:00:00Z",
        "updated_at": "2024-01-15T10:00:00Z"
      }
    }
  ]
}
```

#### Get List Items
**Request:**
```http
GET /frames/{frameId}/lists/{listId}/items
Authorization: Token token="<base64_token>"
```

**Response:**
```json
{
  "data": [
    {
      "id": "item789",
      "type": "list_items",
      "attributes": {
        "name": "Milk",
        "checked": false,
        "created_at": "2024-01-15T10:00:00Z",
        "updated_at": "2024-01-15T10:00:00Z"
      }
    }
  ]
}
```

#### Create List Item
**Request:**
```http
POST /frames/{frameId}/lists/{listId}/items
Authorization: Token token="<base64_token>"
Content-Type: application/json

{
  "data": {
    "type": "list_items",
    "attributes": {
      "name": "Milk",
      "checked": false
    }
  }
}
```

**Response:**
```json
{
  "data": {
    "id": "new_item_id",
    "type": "list_items",
    "attributes": {
      "name": "Milk",
      "checked": false,
      "created_at": "2024-01-15T10:05:00Z",
      "updated_at": "2024-01-15T10:05:00Z"
    }
  }
}
```

#### Update List Item
**Request:**
```http
PATCH /frames/{frameId}/lists/{listId}/items/{itemId}
Authorization: Token token="<base64_token>"
Content-Type: application/json

{
  "data": {
    "type": "list_items",
    "id": "item789",
    "attributes": {
      "name": "Updated Milk",
      "checked": true
    }
  }
}
```

#### Delete List Item (Individual - Non-functional)
**Request:**
```http
DELETE /frames/{frameId}/lists/{listId}/items/{itemId}
Authorization: Token token="<base64_token>"
```

**Status:** ❌ **NOT WORKING** - Endpoint exists but deletion does not occur

#### Bulk Delete List Items (Working Solution)
**Request:**
```http
DELETE /frames/{frameId}/lists/{listId}/list_items/bulk_destroy
Authorization: Token token="<base64_token>"
Content-Type: application/json

{
  "ids": ["item_id_1", "item_id_2", "item_id_3"]
}
```

**Response:**
```http
200 OK
```

**Note:** Only the bulk destruction endpoint is functional for deleting items.

---

### Meals (Meal Sittings)

#### Get Meal Recipes
**Request:**
```http
GET /frames/{frameId}/meals/recipes?include=meal_category
Authorization: Token token="<base64_token>"
```

**Response:**
```json
{
  "data": [
    {
      "id": "recipe_id_1",
      "type": "meal_recipe",
      "attributes": {
        "summary": "Hot Dogs",
        "description": "Ingredients:\n- Hot dogs\n- Hot dog buns\n\nInstructions:\n1. Grill and serve."
      },
      "relationships": {
        "meal_category": {
          "data": {
            "id": "dinner_category_id",
            "type": "meal_category"
          }
        }
      }
    }
  ],
  "included": [
    {
      "id": "dinner_category_id",
      "type": "meal_category",
      "attributes": {
        "label": "Dinner",
        "color": "#915EA1",
        "enabled": true,
        "position": 2
      }
    }
  ]
}
```

**Key Fields:**
- `id`: Skylight recipe ID
- `attributes.summary`: Recipe name/title
- `attributes.description`: Recipe body text (can be `null`)
- `relationships.meal_category.data.id`: Category ID for Breakfast/Lunch/Dinner/Snack

**Notes:**
- Use `include=meal_category` to return category metadata in `included`
- Recipe object `type` is `meal_recipe`

#### Get Single Meal Recipe
**Request:**
```http
GET /frames/{frameId}/meals/recipes/{recipeId}?include=meal_category
Authorization: Token token="<base64_token>"
```

**Response:**
```json
{
  "data": {
    "id": "recipe_id_1",
    "type": "meal_recipe",
    "attributes": {
      "summary": "Hot Dogs",
      "description": "Ingredients:\n- Hot dogs\n- Hot dog buns\n\nInstructions:\n1. Grill and serve."
    },
    "relationships": {
      "meal_category": {
        "data": {
          "id": "dinner_category_id",
          "type": "meal_category"
        }
      }
    }
  },
  "included": [
    {
      "id": "dinner_category_id",
      "type": "meal_category",
      "attributes": {
        "label": "Dinner"
      }
    }
  ]
}
```

#### Create Meal Recipe
**Request:**
```http
POST /frames/{frameId}/meals/recipes?include=meal_category
Authorization: Token token="<base64_token>"
Content-Type: application/json

{
  "meal_category_id": "lunch_category_id",
  "summary": "new recipe test",
  "description": "Ingredients:\n- pepper\n- salt\n- butter\n\nInstructions:\n1. Mix and cook."
}
```

**Response:**
```json
{
  "data": {
    "id": "new_recipe_id",
    "type": "meal_recipe",
    "attributes": {
      "summary": "new recipe test",
      "description": "Ingredients:\n- pepper\n- salt\n- butter\n\nInstructions:\n1. Mix and cook."
    },
    "relationships": {
      "meal_category": {
        "data": {
          "id": "lunch_category_id",
          "type": "meal_category"
        }
      }
    }
  },
  "included": [
    {
      "id": "lunch_category_id",
      "type": "meal_category",
      "attributes": {
        "label": "Lunch"
      }
    }
  ]
}
```

**Required Fields:**
- `meal_category_id`
- `summary`

**Optional Fields:**
- `description` (nullable)

#### Add Recipe Ingredients To Grocery List
**Request:**
```http
POST /frames/{frameId}/meals/recipes/{recipeId}/add_to_grocery_list
Authorization: Token token="<base64_token>"
```

**Response:**
```json
{
  "data": {
    "id": "recipe_id_1",
    "type": "meal_recipe",
    "attributes": {
      "summary": "Hot Dogs",
      "description": "Ingredients:\n- Hot dogs\n- Hot dog buns\n\nInstructions:\n1. Grill and serve."
    }
  },
  "meta": {
    "auto_creation_intent_id": 12345678
  }
}
```

**Notes:**
- Request body is empty (`Content-Length: 0`)
- Response includes `meta.auto_creation_intent_id` used by Skylight for async grocery-list creation flow

#### Get Meal Categories
**Request:**
```http
GET /frames/{frameId}/meals/categories
Authorization: Token token="<base64_token>"
```

**Response:**
```json
{
  "data": [
    {
      "id": "breakfast_category_id",
      "type": "meal_category",
      "attributes": {
        "label": "Breakfast",
        "color": "#A8D4D3",
        "enabled": true,
        "position": 0
      }
    },
    {
      "id": "lunch_category_id",
      "type": "meal_category",
      "attributes": {
        "label": "Lunch",
        "color": "#F66951",
        "enabled": true,
        "position": 1
      }
    },
    {
      "id": "dinner_category_id",
      "type": "meal_category",
      "attributes": {
        "label": "Dinner",
        "color": "#915EA1",
        "enabled": true,
        "position": 2
      }
    },
    {
      "id": "snack_category_id",
      "type": "meal_category",
      "attributes": {
        "label": "Snack",
        "color": "#FDC36D",
        "enabled": false,
        "position": 3
      }
    }
  ]
}
```

#### Get Meal Sittings (Date Range)
**Request:**
```http
GET /frames/{frameId}/meals/sittings?date_min=2026-03-01&date_max=2026-04-01&include=meal_category,meal_recipe
Authorization: Token token="<base64_token>"
```

**Response:**
```json
{
  "data": [
    {
      "id": "sitting123",
      "type": "meal_sitting",
      "attributes": {
        "summary": "Pancakes and Eggs",
        "description": "",
        "note": "",
        "rrule": null,
        "recurring": false,
        "instances": ["2026-03-01"]
      },
      "relationships": {
        "meal_category": {
          "data": {
            "id": "breakfast_category_id",
            "type": "meal_category"
          }
        },
        "meal_recipe": {
          "data": {
            "id": "recipe456",
            "type": "meal_recipe"
          }
        }
      }
    }
  ],
  "included": [
    {
      "id": "breakfast_category_id",
      "type": "meal_category",
      "attributes": {
        "label": "Breakfast",
        "color": "#A8D4D3",
        "enabled": true,
        "position": 0
      }
    },
    {
      "id": "recipe456",
      "type": "meal_recipe",
      "attributes": {
        "summary": "Pancakes and Eggs Recipe"
      }
    }
  ],
  "meta": {
    "date_min": "2026-03-01",
    "date_max": "2026-04-01"
  }
}
```

**Key Fields:**
- `id`: Skylight meal sitting ID
- `attributes.summary`: Meal name/description
- `attributes.instances[]`: One or more meal dates (YYYY-MM-DD)
- `attributes.rrule`: Recurrence rule when recurring
- `attributes.recurring`: Whether sitting is recurring
- `meal_category.label`: Meal type (Breakfast, Lunch, Dinner, Snacks)

#### Create Meal Sitting
**Request:**
```http
POST /frames/{frameId}/meals/sittings?date_min=2026-03-01&date_max=2026-04-01&include=meal_category,meal_recipe
Authorization: Token token="<base64_token>"
Content-Type: application/json

{
  "meal_recipe_id": "recipe456",
  "meal_category_id": "dinner_category_id",
  "add_to_grocery_list": false,
  "date": "2026-03-01",
  "note": null,
  "rrule": null,
  "description": null
}
```

**Response:**
```json
{
  "data": [
    {
      "id": "new_sitting_id",
      "type": "meal_sitting",
      "attributes": {
        "summary": "Pancakes and Eggs",
        "description": "",
        "note": null,
        "rrule": null,
        "recurring": false,
        "instances": ["2026-03-01"]
      },
      "relationships": {
        "meal_category": {
          "data": {
            "id": "dinner_category_id",
            "type": "meal_category"
          }
        },
        "meal_recipe": {
          "data": {
            "id": "recipe456",
            "type": "meal_recipe"
          }
        }
      }
    }
  ],
  "included": [
    {
      "id": "dinner_category_id",
      "type": "meal_category",
      "attributes": {
        "label": "Dinner"
      }
    },
    {
      "id": "recipe456",
      "type": "meal_recipe",
      "attributes": {
        "summary": "Pancakes and Eggs Recipe"
      }
    }
  ],
  "meta": {
    "date_min": "2026-03-01",
    "date_max": "2026-04-01"
  }
}
```

**Observed Behavior (Live Validation):**
- Multiple meal sittings with the same `meal_category_id` and `date` can coexist (they are separate records, not upserts).
- Validated on March 7, 2026: successfully created and read back 25 separate dinner sittings for the same date.
- Practical limit was **not** reached at 25 entries.
- Immediate `POST /meals/sittings` response may show `attributes.instances: []`; follow-up `GET` calls return the expected date in `instances`.
- When `meal_recipe_id` is provided, `summary` must be blank (`null`); providing a non-blank summary returns `422` with `{"errors":{"summary":["must be blank"]}}`.
- `POST /meals/sittings` may return `data` as an array even for a single created sitting.

#### Get Meal Sitting Instances (Single Sitting)
**Request:**
```http
GET /frames/{frameId}/meals/sittings/{sittingId}/instances?date_min=2026-03-01&date_max=2026-04-01&include=meal_category,meal_recipe
Authorization: Token token="<base64_token>"
```

#### Delete Meal Sitting Instance
**Request:**
```http
DELETE /frames/{frameId}/meals/sittings/{sittingId}/instances/{date}?date_min=2026-03-01&date_max=2026-04-01&include=meal_category,meal_recipe
Authorization: Token token="<base64_token>"
```

**Response:**
```json
{
  "data": [],
  "included": [],
  "meta": {
    "date_min": "2026-03-01",
    "date_max": "2026-04-01",
    "deleted_sitting_ids": [28931735]
  }
}
```

#### Update Meal Sitting (Unverified In This HAR)
No `PUT /frames/{frameId}/meals/sittings/{sittingId}` calls were captured in `ourskylight.com2.har`. Keep this endpoint as unverified until a request/response sample is recorded.

---

## API Behavior Notes

### Paprika Specific
1. **Gzip Compression**: Responses MAY be gzip compressed (check for `\x1f\x8b` magic bytes)
2. **All-or-Nothing**: GET endpoints return ALL items from ALL lists/categories
3. **Client-Generated IDs**: Must generate UUID4 (uppercase) for new items
4. **Soft Delete Only**: True deletion not supported — use `purchased: true` for groceries, `in_trash: true` for recipes
5. **Rate Limits**: Unknown - recommend 60+ second intervals
6. **Multiple Lists**: Must filter items by `list_uid` client-side
7. **Unofficial API**: May break with app updates, no official documentation
8. **Token Expiration**: Unknown duration - handle 401 gracefully
9. **Aisle Auto-Assignment**: Server assigns aisles based on `ingredient`/`name` - leave `aisle` field empty when creating
10. **Preserve Aisles**: Don't overwrite aisle field when syncing - only sync `name`, `purchased`, timestamps
11. **Two-Step Recipe Sync**: `/sync/recipes/` returns only `{uid, hash}` pairs; must fetch each recipe individually via `/sync/recipe/{uid}/`
12. **No Bulk Recipe Create**: `POST /v2/sync/recipes/` (plural) returns 500 errors; use individual `/sync/recipe/{uid}/` endpoint
13. **Recipe Hash**: Any 64-char hex string works; server does not strictly validate format. Update hash when content changes
14. **Full Object Required**: Recipe POST/update requires ALL fields, not partial updates

### Skylight Specific
1. **JSON:API Format**: All responses follow JSON:API specification
2. **Include Parameter**: Use `?include=` for relationship data
3. **Date Filtering**: Meal sittings use `date_min` and `date_max` query parameters
4. **Meal Categories**: Must map meal types to category IDs via `/meals/categories`
5. **Individual Deletion Broken**: Only bulk destroy endpoint works for list item deletion
6. **Meal Recipes API**: `GET/POST /meals/recipes` and `GET /meals/recipes/{id}` are functional with `include=meal_category`
7. **Recipe to Grocery Bridge**: `POST /meals/recipes/{id}/add_to_grocery_list` returns `meta.auto_creation_intent_id`
8. **Recipe Types**: Recipe objects use `type: "meal_recipe"` with category relationship `type: "meal_category"`
9. **Sitting Instance Deletion**: Observed delete path is `DELETE /meals/sittings/{sittingId}/instances/{date}` (not base `/meals/sittings/{sittingId}`)
10. **Multiple Sittings Per Day**: Observed that at least 25 distinct sittings can exist for the same date and meal category (e.g., dinner) without API rejection
11. **Create Response Timing**: Newly created sittings may return `instances: []` in immediate POST response, but subsequent GET endpoints return the correct date instances
12. **Recipe-Linked Sitting Validation**: If `meal_recipe_id` is set, `summary` must be blank (`null`) or the API returns `422` (`summary must be blank`)
13. **Create Response Shape Variance**: `POST /meals/sittings` can return `data` as a list for single-item create responses

### Common Patterns
- Both APIs use bearer token authentication
- Both support create, read, update, delete operations
- Error responses typically include descriptive messages
- Timestamps are in ISO 8601 format

---

## Rate Limiting & Best Practices

### Paprika
- **Conservative approach**: Wait 60+ seconds between requests
- **Token caching**: Cache bearer tokens until 401 response
- **Batch operations**: Use arrays for multiple item operations

### Skylight
- **Rate limits**: Unknown, be conservative
- **Base64 encoding**: Always encode userId:userToken for auth
- **JSON:API compliance**: Follow specification for request structure

---

## Troubleshooting

### Common Errors

**Paprika 401 Unauthorized:**
- Token expired, re-authenticate with V1 login

**Paprika 404 on DELETE:**
- True deletion not supported, use soft delete

**Paprika gzip compression issues:**
- Check for gzip magic bytes `\x1f\x8b` before decompressing
- Some responses are not compressed

**Paprika error responses:**
- Standard format: `{"error": {"code": 0, "message": "Invalid data."}}`
- Success responses: GET returns `{"result": [...]}`, POST returns `{"result": true}`

**Skylight Individual Delete Fails:**
- Individual DELETE /items/{id} endpoint non-functional
- Use bulk_destroy endpoint instead with array of IDs

**Skylight 404 on meal operations:**
- Check frame_id is correct
- Verify meal_category_id exists

**Gzip decompression errors:**
- Check for gzip magic bytes before decompressing
- Some responses are not compressed

---

*Last updated: 2026-02-06*
*Based on reverse engineering, actual API responses, and community implementations*
