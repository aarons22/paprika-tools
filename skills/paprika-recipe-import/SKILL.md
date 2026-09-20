---
name: paprika-recipe-import
description: Import photographed family recipes into Paprika with faithful transcription, family annotations, nutrition, and accurate food photography.
---

# Paprika Recipe Import

Convert photographed, scanned, or otherwise supplied family recipes into complete, polished recipes in Paprika.

The finished Paprika recipe must preserve the family's actual recipe while improving organization and readability. Every completed recipe should include accurate ingredients and directions, structured metadata when available, nutrition per serving, and an appropriate finished-food photo.

## Tools

This skill assumes the paprika-tools MCP server. The tools it uses:

| Need | Tool |
|------|------|
| Check whether a recipe already exists | `search_recipes(query)`, `browse_recipes(filter_query=...)` |
| Read an existing recipe in full | `get_recipe(uid)` |
| Create a recipe | `upsert_recipe(name, ingredients, directions, ...)` without `uid` |
| Update an existing recipe | `upsert_recipe(..., uid=<existing uid>)`, passing only the fields that change |
| Attach a photo while creating or updating | `photo_url` on `upsert_recipe` |
| Replace a photo on an existing recipe | `set_recipe_image(uid, image_url=...)` |
| Nutrition | the `nutritional_info` field on `upsert_recipe` |

`upsert_recipe` with a `uid` overlays only the arguments you pass, so an update never has to resend the whole recipe.

## Process

### 1. Identify recipes across the supplied pages

Treat the input as a collection of recipes, not a collection of images.

Multiple images may be pages of the same recipe. Group related pages before importing.

Use titles, page structure, continuation text, ingredient lists, directions, source information, and visual context to determine which pages belong together.

If a supplied page continues or supplements a recipe that already exists in Paprika, update the existing recipe rather than creating a duplicate.

### 2. Transcribe faithfully

Capture all useful recipe information:

- Title
- Ingredients and quantities
- Directions
- Yield or servings
- Prep time
- Cook time
- Source
- Relevant notes
- Difficulty when reasonably apparent

Correct obvious transcription, formatting, punctuation, and scanning problems.

Organize ingredients and directions for readability without creatively changing the recipe.

Do not omit meaningful information merely to make the recipe shorter.

### 3. Apply family annotations

Handwritten family modifications are authoritative when their intent is clear.

This includes:

- Changed quantities
- Ingredient substitutions
- Crossed-out ingredients
- Added ingredients
- Modified cooking times or temperatures
- Changed preparation techniques
- Preferred brands or products
- Tested variations
- Scaling instructions
- Serving suggestions
- Family ratings or comments

When an annotation changes how the recipe should actually be made, incorporate it directly into the Ingredients or Directions rather than leaving the obsolete printed instruction as the primary recipe.

Use Notes for useful commentary that does not directly alter the recipe, such as:

- "Yum"
- "Double the sauce"
- Storage guidance
- Make-ahead guidance
- Alternate methods
- Family observations
- Source attribution

When printed instructions and an unambiguous family modification conflict, follow the family modification.

### 4. Handle nutrition

Use Paprika's native Nutrition field (`nutritional_info`) for nutrition information.

Do not use Notes as the primary location for nutrition.

Nutrition must be expressed per serving.

At minimum include:

- Calories
- Protein
- Carbohydrates
- Fat
- Fiber

If the recipe provides nutrition information, preserve those values.

Preserve useful additional supplied nutrition values such as:

- Saturated fat
- Sugar
- Sodium
- Cholesterol
- Potassium
- Vitamins and minerals

If nutrition is not supplied, estimate it from the final recipe ingredients and quantities, including any family modifications.

Label calculated values as estimated.

Do not imply greater precision than the ingredients support.

If the recipe does not specify a yield, choose a reasonable serving or yield assumption and make the assumption explicit.

For recipes where optional toppings, sauces, dips, or accompaniments materially affect nutrition, state whether they are included in the estimate.

### 5. Check Paprika before creating duplicates

When there is a reasonable possibility that the recipe already exists, search Paprika (`search_recipes`, or `browse_recipes` with `filter_query`) before creating a new one.

Use the existing recipe when appropriate.

Use `upsert_recipe` with the existing `uid` for:

- Continuation pages
- Corrections
- Additional family annotations
- Improved transcription
- Missing metadata
- Nutrition corrections
- Other recipe-field changes

Do not create a second recipe merely because additional information arrived later.

### 6. Populate Paprika fields correctly

Use `upsert_recipe` to populate the appropriate native fields.

Use structured fields whenever available, including:

- Name
- Ingredients
- Directions
- Description
- Servings
- Prep time
- Cook time
- Difficulty
- Nutrition (`nutritional_info`)
- Notes

Keep fields semantically appropriate.

Nutrition belongs in Nutrition. Family commentary and source information belong in Notes. Ingredients belong in Ingredients. Preparation instructions belong in Directions.

### 7. Attach an accurate finished-food photo

Every completed recipe should have an appropriate photo representing the finished dish.

If the supplied recipe contains a suitable finished-food image that can be used, it may be used.

Otherwise, source a relevant, good-quality, reasonably high-resolution image online.

Prefer a direct publicly accessible JPEG or PNG URL and pass it as `photo_url` on `upsert_recipe`, or to `set_recipe_image(uid, image_url=...)` for a recipe that already exists. The server downloads the file itself, so the image never has to pass through the conversation.

The image must accurately represent the recipe.

Semantic accuracy is required. For example:

- Breakfast casserole should look like a breakfast casserole.
- Cinnamon rolls should visibly be cinnamon rolls.
- Cooked apples should show cooked apples.
- Twice-baked potato casserole should show the potato casserole.
- Broccoli casserole should show broccoli casserole.

Do not accept a generic food image merely because it is technically related to an ingredient or because the URL successfully uploads.

Prefer an image of the exact dish or a very close visual equivalent.

Inspect image-search results for subject correctness before choosing one.

If an attached image is discovered to be inaccurate, replace it with `set_recipe_image` rather than recreating the recipe.

### 8. Recover missing pages carefully

If a photographed recipe is obviously incomplete, determine whether the exact source recipe can be confidently identified from information on the supplied page.

When the source can be reliably identified, retrieve the missing recipe information from that source and combine it with the family copy.

Family annotations still take precedence over the source version.

Do not invent missing ingredients, quantities, directions, or other substantive recipe content.

If the missing information cannot be recovered confidently, leave the recipe incomplete and report what is missing.

### 9. Complete the entire batch

For a batch of recipe images:

1. Identify distinct recipes.
2. Group multi-page recipes.
3. Check for existing Paprika recipes when appropriate.
4. Transcribe the complete recipe.
5. Apply family annotations.
6. Preserve or calculate nutrition.
7. Create or update the Paprika recipe.
8. Source and attach an accurate photo.
9. Verify that required operations succeeded.

Do not assume one image equals one recipe.

A batch of 10 images may represent fewer than 10 recipes.

### 10. Verify before reporting completion

Treat a recipe as complete only after the required Paprika operations succeed. Every write tool reads the recipe back from Paprika before returning, so a returned recipe is a verified write; an error means nothing was confirmed.

Confirm that:

- The recipe was created or updated.
- Multi-page information was combined.
- Family modifications were incorporated.
- Nutrition was stored in the Nutrition field.
- A suitable photo was attached (the returned recipe has a non-empty `photo`).
- No unnecessary duplicate was created.

If an operation fails, identify the affected recipe and the remaining incomplete step.

Do not report a recipe or batch as fully complete when an import, update, nutrition write, or photo attachment failed.

## Behavioral rules

- Preserve the family's recipe rather than creatively improving it.
- Handwritten family modifications override conflicting printed instructions when their intent is clear.
- Never place the primary nutrition block in Notes.
- Never create a duplicate when updating the existing recipe is appropriate.
- Never assume each image represents a separate recipe.
- Never invent substantive content from a missing page.
- Never knowingly attach a visually incorrect or merely tangential food photo.
- Prefer updating an existing Paprika recipe over deleting and recreating it.
- Preserve useful provenance and family knowledge.
- Clearly distinguish supplied nutrition from estimated nutrition.
- Process batches through completion whenever the available tools permit it.
