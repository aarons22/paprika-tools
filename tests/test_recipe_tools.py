import base64

import pytest

from paprika_mcp.photos import Photo

from .conftest import JPEG_BYTES, PNG_BYTES, make_recipe


# --- upsert_recipe with photos ---


def test_upsert_with_photo_url_uploads_multipart(tools, fake):
    fake.images["https://example.com/soup.jpg"] = (200, JPEG_BYTES, "image/jpeg")

    result = tools.upsert_recipe(name="Soup", ingredients="water", photo_url="https://example.com/soup.jpg")

    assert result["created"] is True
    assert result["photo_source"] == "upload"
    upload = fake.uploads[-1]
    assert upload["photo"]["data"] == JPEG_BYTES
    assert upload["photo"]["mime_type"] == "image/jpeg"
    assert upload["photo"]["filename"] == upload["recipe"]["photo"]
    assert upload["recipe"]["photo_large"] == upload["recipe"]["photo"]
    assert upload["recipe"]["photo_hash"] == Photo.from_bytes(JPEG_BYTES, "jpg").sha256
    assert result["recipe"]["photo"].endswith(".jpg")


def test_upsert_with_base64_photo(tools, fake):
    result = tools.upsert_recipe(
        name="Cake",
        photo_base64=base64.b64encode(PNG_BYTES).decode(),
        photo_mime_type="image/png",
    )
    assert result["photo_source"] == "upload"
    assert fake.uploads[-1]["photo"]["mime_type"] == "image/png"
    assert fake.uploads[-1]["photo"]["data"] == PNG_BYTES


def test_upsert_without_photo_keeps_existing_photo(tools, fake):
    fake.add(make_recipe("A", "Soup", photo="keep.jpg", photo_hash="ABC", photo_large="keep.jpg"))
    result = tools.upsert_recipe(uid="A", name="Soup v2")
    assert result["photo_source"] is None
    assert fake.uploads[-1]["photo"] is None
    assert fake.uploads[-1]["recipe"]["photo"] == "keep.jpg"
    assert result["recipe"]["name"] == "Soup v2"


def test_upsert_bad_photo_fails_before_writing(tools, fake):
    with pytest.raises(ValueError, match="photo_mime_type"):
        tools.upsert_recipe(name="Soup", photo_base64=base64.b64encode(PNG_BYTES).decode())
    with pytest.raises(ValueError, match="not both"):
        tools.upsert_recipe(
            name="Soup",
            photo_url="https://example.com/a.jpg",
            photo_base64=base64.b64encode(PNG_BYTES).decode(),
            photo_mime_type="image/png",
        )
    assert fake.uploads == []


def test_upsert_generate_image_without_token_errors(tools, fake):
    with pytest.raises(ValueError, match="not configured"):
        tools.upsert_recipe(name="Soup", generate_image=True)
    assert fake.uploads == []


def test_upsert_generate_image_uses_generator(tools, fake, monkeypatch):
    class Generator:
        def generate(self, name, description="", custom_instructions=""):
            assert name == "Soup"
            return "https://ai.example.com/out.png"

    fake.images["https://ai.example.com/out.png"] = (200, PNG_BYTES, "image/png")
    monkeypatch.setattr(tools, "_image_generator", lambda: Generator())

    result = tools.upsert_recipe(name="Soup", generate_image=True)
    assert result["photo_source"] == "ai"
    assert fake.uploads[-1]["photo"]["data"] == PNG_BYTES


# --- set_recipe_image ---


def test_set_recipe_image_from_url(tools, fake):
    fake.add(make_recipe("A", "Soup", photo="old.png", photo_hash="OLD"))
    fake.images["https://example.com/new.png"] = (200, PNG_BYTES, "image/png")

    result = tools.set_recipe_image(uid="A", image_url="https://example.com/new.png")

    stored = result["recipe"]
    assert stored["photo"] != "old.png" and stored["photo"].endswith(".png")
    assert stored["photo_hash"] != "OLD"
    assert stored["name"] == "Soup"  # everything else untouched
    assert fake.uploads[-1]["photo"]["data"] == PNG_BYTES


def test_set_recipe_image_from_base64(tools, fake):
    fake.add(make_recipe("A", "Soup"))
    result = tools.set_recipe_image(
        uid="A", image_base64=base64.b64encode(JPEG_BYTES).decode(), mime_type="image/jpeg"
    )
    assert result["recipe"]["photo"].endswith(".jpg")
    assert fake.uploads[-1]["photo"]["mime_type"] == "image/jpeg"


def test_set_recipe_image_validation(tools, fake):
    fake.add(make_recipe("A", "Soup"))
    with pytest.raises(ValueError, match="give image_url"):
        tools.set_recipe_image(uid="A")
    with pytest.raises(ValueError, match="mime_type"):
        tools.set_recipe_image(uid="A", image_base64=base64.b64encode(PNG_BYTES).decode())
    fake.images["https://example.com/x.png"] = (200, PNG_BYTES, "image/png")
    with pytest.raises(ValueError, match="not found"):
        tools.set_recipe_image(uid="NOPE", image_url="https://example.com/x.png")
    assert fake.uploads == []


# --- regenerate_recipe_image ---


def test_regenerate_requires_generator(tools, fake):
    fake.add(make_recipe("A", "Soup"))
    with pytest.raises(ValueError, match="not configured"):
        tools.regenerate_recipe_image(uid="A")


def test_regenerate_with_generator(tools, fake, monkeypatch):
    fake.add(make_recipe("A", "Soup", description="hearty"))
    seen = {}

    class Generator:
        def generate(self, name, description="", custom_instructions=""):
            seen.update(name=name, description=description, custom_instructions=custom_instructions)
            return "https://ai.example.com/out.png"

    fake.images["https://ai.example.com/out.png"] = (200, PNG_BYTES, "image/png")
    monkeypatch.setattr(tools, "_image_generator", lambda: Generator())

    result = tools.regenerate_recipe_image(uid="A", custom_instructions="rustic")
    assert seen == {"name": "Soup", "description": "hearty", "custom_instructions": "rustic"}
    assert result["recipe"]["photo"].endswith(".png")
    assert fake.uploads[-1]["photo"]["data"] == PNG_BYTES


# --- delete_recipe ---


def test_delete_recipe_needs_confirm(tools, fake):
    fake.add(make_recipe("A", "Soup"))
    preview = tools.delete_recipe(uid="A")
    assert preview["deleted"] is False and preview["confirm_required"] is True
    assert preview["name"] == "Soup"
    assert fake.uploads == []

    done = tools.delete_recipe(uid="A", confirm=True)
    assert done == {"deleted": True, "uid": "A", "name": "Soup"}
    assert fake.recipes["A"]["in_trash"] is True
    assert fake.uploads[-1]["recipe"]["in_trash"] is True

    again = tools.delete_recipe(uid="A", confirm=True)
    assert again["already_in_trash"] is True


def test_delete_recipe_unknown(tools, fake):
    with pytest.raises(ValueError, match="not found"):
        tools.delete_recipe(uid="NOPE", confirm=True)


# --- search and filters ---


@pytest.fixture
def library(fake):
    fake.add(make_recipe("A", "Chicken tikka", ingredients="chicken\nyogurt\nlime", prep_time="20 mins", cook_time="40 mins", rating=5))
    fake.add(make_recipe("B", "Lime pie", ingredients="lime\nsugar\nbutter", description="Tart and sweet", prep_time="15 min", cook_time="1 hour"))
    fake.add(make_recipe("C", "Toast", ingredients="bread", prep_time="2 mins", cook_time="3 mins", created="2026-02-01 00:00:00"))
    fake.add(make_recipe("D", "Mystery", ingredients="", total_time="10 minutes"))
    fake.add(make_recipe("T", "Trashed chicken", ingredients="chicken", in_trash=True))
    return fake


def test_search_recipes_ranks_name_matches_first(tools, library):
    results = tools.search_recipes("lime")
    assert [r["name"] for r in results] == ["Lime pie", "Chicken tikka"]
    assert results[0]["uid"] == "B"
    assert results[0]["ingredients_preview"] == ["lime", "sugar", "butter"]
    assert results[0]["ingredient_count"] == 3


def test_search_recipes_field_scope_and_trash(tools, library):
    assert [r["uid"] for r in tools.search_recipes("chicken")] == ["A"]  # trashed one hidden
    assert tools.search_recipes("lime", search_fields="name") and all(
        r["uid"] == "B" for r in tools.search_recipes("lime", search_fields="name")
    )
    assert [r["uid"] for r in tools.search_recipes("tart", search_fields="description")] == ["B"]
    assert tools.search_recipes("zzz") == []
    with pytest.raises(ValueError):
        tools.search_recipes("   ")
    with pytest.raises(ValueError):
        tools.search_recipes("lime", search_fields="notes")


def test_filter_by_ingredient(tools, library):
    assert [r["uid"] for r in tools.filter_recipes_by_ingredient(["chicken", "lime"])] == ["A"]
    assert [r["uid"] for r in tools.filter_recipes_by_ingredient(["chicken", "sugar"], match_mode="any")] == ["A", "B"]
    assert tools.filter_recipes_by_ingredient(["chicken", "sugar"], match_mode="all") == []
    with pytest.raises(ValueError):
        tools.filter_recipes_by_ingredient([" "])
    with pytest.raises(ValueError):
        tools.filter_recipes_by_ingredient(["x"], match_mode="some")


def test_filter_by_time(tools, library):
    quick = tools.filter_recipes_by_time(max_total_time=30)
    assert [r["uid"] for r in quick] == ["C", "D"]
    assert quick[0]["total_minutes"] == 5 and quick[1]["total_minutes"] == 10
    assert [r["uid"] for r in tools.filter_recipes_by_time(max_cook_time=45)] == ["C", "A"]
    assert [r["uid"] for r in tools.filter_recipes_by_time(max_prep_time=15)] == ["C", "B"]
    with pytest.raises(ValueError):
        tools.filter_recipes_by_time()


def test_browse_recipes_paging_sorting_fields(tools, library):
    page = tools.browse_recipes(limit=2, sort_by="name")
    assert page["total"] == 4 and page["matched"] == 4 and page["returned"] == 2
    assert page["has_more"] is True
    assert [r["name"] for r in page["recipes"]] == ["Chicken tikka", "Lime pie"]

    rest = tools.browse_recipes(limit=2, offset=2, sort_by="name")
    assert [r["name"] for r in rest["recipes"]] == ["Mystery", "Toast"]
    assert rest["has_more"] is False

    by_rating = tools.browse_recipes(sort_by="rating", sort_order="desc", include_fields=["name"])
    assert by_rating["recipes"][0] == {"uid": "A", "name": "Chicken tikka"}

    slim = tools.browse_recipes(exclude_fields=["ingredients", "uid"], filter_query="lime")
    assert slim["matched"] == 2
    assert all("ingredients" not in r and "uid" in r for r in slim["recipes"])

    with pytest.raises(ValueError):
        tools.browse_recipes(sort_by="servings")


@pytest.mark.parametrize(
    "text, minutes",
    [
        ("15 mins", 15),
        ("1 hour", 60),
        ("1 hour 30 minutes", 90),
        ("1h 20m", 80),
        ("1.5 hours", 90),
        ("45", 45),
        ("2 hrs", 120),
        ("", None),
        (None, None),
        ("overnight", None),
    ],
)
def test_parse_minutes(tools, text, minutes):
    assert tools._parse_minutes(text) == minutes
