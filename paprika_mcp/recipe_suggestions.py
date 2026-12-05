"""Read-only recipe suggestions from the existing ingredient-text index."""

from __future__ import annotations

import re
from typing import Any

from .client import PaprikaClient
from .recipe_cache import RecipeCache
from .tasks import parse_ingredient_line

_STAPLES = {"salt", "pepper", "water", "oil", "olive oil", "butter", "sugar", "flour"}
_PROTEINS = {"chicken", "beef", "pork", "turkey", "fish", "salmon", "shrimp", "tofu", "eggs"}
_DISH_WORDS = {"taco", "pie", "salad", "soup", "stew", "pasta", "curry", "sandwich", "slaw", "bowl", "pizza"}
_NAME_STOP = {"and", "with", "the", "a", "an", "of", "for", "in"}


def _normalized(text: str) -> str:
    value = re.sub(r"[^\w\s]", " ", text.casefold())
    return " ".join(value.split())


def _variants(ingredient: str) -> set[str]:
    words = _normalized(ingredient).split()
    if not words:
        return set()
    phrase = " ".join(words)
    variants = {phrase}
    last = words[-1]
    if last.endswith("ies") and len(last) > 4:
        variants.add(" ".join(words[:-1] + [last[:-3] + "y"]))
    elif last.endswith("s") and not last.endswith("ss") and len(last) > 3:
        variants.add(" ".join(words[:-1] + [last[:-1]]))
    else:
        variants.add(" ".join(words[:-1] + [last + "s"]))
    return variants


def _matches(needle: str, line: str) -> bool:
    haystack = f" {_normalized(line)} "
    return any(f" {variant} " in haystack for variant in _variants(needle))


def _ingredient_lines(recipe: dict) -> list[str]:
    return [line.strip() for line in str(recipe.get("_ingredients") or recipe.get("ingredients") or "").splitlines()
            if parse_ingredient_line(line)]


def _name_tokens(name: str) -> set[str]:
    return set(_normalized(name).split()) - _NAME_STOP


def _variety_score(source: dict | None, candidate: dict) -> tuple[int, str]:
    if source is None:
        return 0, "Uses an ingredient you want to use up."
    source_words = _name_tokens(str(source.get("name") or ""))
    candidate_words = _name_tokens(str(candidate.get("name") or ""))
    shared_dish = source_words & candidate_words & _DISH_WORDS
    shared_other = source_words & candidate_words - _DISH_WORDS
    source_categories = {str(c).casefold() for c in source.get("categories") or []}
    candidate_categories = {str(c).casefold() for c in candidate.get("categories") or []}
    score = -5 * len(shared_dish) - len(shared_other)
    if source_categories & candidate_categories:
        score -= 1
    if shared_dish:
        return score, "Uses the ingredient in a similar type of dish."
    return score, "Uses the ingredient in a different dish."


def _index_note(pending: int, indexed: int) -> str | None:
    if pending < 0:
        return "Recipe indexing is starting. Suggestions may be incomplete."
    if pending:
        return f"Searched {indexed} indexed recipes; {pending} more remain. Suggestions may be incomplete."
    return None


def _suggest(
    client: PaprikaClient, cache: RecipeCache, key: str, ingredients: list[str],
    *, source: dict | None, exclude_recipe_uids: list[str] | None, limit: int,
    account: str | None,
) -> dict[str, Any]:
    if not 1 <= limit <= 50:
        raise ValueError("limit must be between 1 and 50")
    wanted = list(dict.fromkeys(i.strip() for i in ingredients if i.strip()))
    if not wanted:
        raise ValueError("ingredients must contain at least one name")
    refreshed = cache.refresh(client, key, account)
    excluded = {uid.casefold() for uid in exclude_recipe_uids or []}
    if source and source.get("uid"):
        excluded.add(str(source["uid"]).casefold())
    results = []
    for candidate in refreshed.recipes:
        if candidate.get("in_trash") or str(candidate.get("uid") or "").casefold() in excluded:
            continue
        lines = _ingredient_lines(candidate)
        matches = [
            {"ingredient": ingredient, "recipe_lines": [line for line in lines if _matches(ingredient, line)]}
            for ingredient in wanted
        ]
        matches = [match for match in matches if match["recipe_lines"]]
        if not matches:
            continue
        variety, reason = _variety_score(source, candidate)
        view = {"uid": candidate.get("uid"), "name": candidate.get("name"),
                "matched_ingredients": matches, "reason": reason}
        if candidate.get("rating"):
            view["rating"] = candidate["rating"]
        if candidate.get("total_time"):
            view["total_time"] = candidate["total_time"]
        results.append((len(matches), variety, candidate.get("rating") or 0, view))
    results.sort(key=lambda row: (-row[0], -row[1], -row[2], str(row[3]["name"] or "").casefold()))
    response: dict[str, Any] = {"ingredients": wanted, "total_matches": len(results),
                                "recipes": [row[3] for row in results[:limit]]}
    note = _index_note(refreshed.pending, len(refreshed.recipes))
    if note:
        response["note"] = note
    return response


def find_recipes_using(
    client: PaprikaClient, cache: RecipeCache, key: str, ingredients: list[str],
    exclude_recipe_uids: list[str] | None = None, limit: int = 10,
    account: str | None = None,
) -> dict[str, Any]:
    """Suggest indexed recipes using any of the named ingredients."""
    return _suggest(client, cache, key, ingredients, source=None,
                    exclude_recipe_uids=exclude_recipe_uids, limit=limit, account=account)


def find_recipes_for_leftovers(
    client: PaprikaClient, cache: RecipeCache, key: str, recipe_uid: str,
    ingredients: list[str] | None = None, exclude_recipe_uids: list[str] | None = None,
    limit: int = 5, account: str | None = None,
) -> dict[str, Any]:
    """Find different dishes for likely extra ingredients from one recipe."""
    source = client.get_recipe(recipe_uid)
    if source.get("in_trash"):
        raise ValueError("The source recipe is in the trash")
    source_names = [parsed[1] for line in str(source.get("ingredients") or "").splitlines()
                    if (parsed := parse_ingredient_line(line))]
    if ingredients is None:
        wanted = [name for name in source_names
                  if _normalized(name) not in _STAPLES | _PROTEINS]
    else:
        wanted = [name.strip() for name in ingredients if name.strip()]
        missing = [name for name in wanted if not any(_matches(name, line) for line in source_names)]
        if missing:
            raise ValueError(f"Not found in source recipe: {', '.join(missing)}")
    if not wanted:
        return {"source_recipe": {"uid": source.get("uid"), "name": source.get("name")},
                "ingredients": [], "total_matches": 0, "recipes": []}
    result = _suggest(client, cache, key, wanted, source=source,
                      exclude_recipe_uids=exclude_recipe_uids, limit=limit, account=account)
    result["source_recipe"] = {"uid": source.get("uid"), "name": source.get("name")}
    result["leftover_estimate"] = "These ingredients may leave extras; package sizes and actual leftovers are unknown."
    return result
