"""Optional AI food photography through Replicate.

Only used when a Replicate API token is configured (REPLICATE_API_TOKEN or
`[replicate] api_token` in config.toml) and the `replicate` package is
installed (`pip install paprika-mcp[ai]`). Prompt design follows
sandordaroczi/paprika-mcp-python-server, which this was ported from.
"""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "black-forest-labs/flux-2-klein-4b"

BASE_PROMPT = (
    "Professional close-up food photography of {name}: {description}. "
    "Extreme close-up with food filling entire frame, "
    "generous hearty home-cooked portions, "
    "vibrant saturated colors, bright natural lighting, "
    "authentic, macro lens perspective, "
    "high resolution, appetizing"
)


def _split_brief_ingredients(description: str) -> tuple[str, str]:
    """Pull a leading "Ingredients: a, b, c" line out of a description."""
    if not description:
        return "", ""
    match = re.match(
        r"^Ingredients?\s*:\s*([^\n]+)(?:\n\n?(.*))?$",
        description.strip(),
        re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return "", description.strip()
    return match.group(1).strip(), (match.group(2) or "").strip()


def build_prompt(name: str, description: str = "", custom_instructions: str = "") -> str:
    ingredients, rest = _split_brief_ingredients(description)
    if ingredients:
        detail = f"{ingredients}. {rest}" if rest else ingredients
    else:
        detail = rest or name.strip()
    prompt = BASE_PROMPT.format(name=name.strip(), description=detail)
    if custom_instructions and custom_instructions.strip():
        prompt = f"{prompt}, {custom_instructions.strip()}"
    return prompt


class ImageGenerator:
    """Generate a food photo URL for a recipe with Replicate's FLUX model."""

    def __init__(self, api_token: str, model: str = DEFAULT_MODEL, timeout: float = 90) -> None:
        self.api_token = api_token
        self.model = model
        self.timeout = timeout
        self._client = None

    def _replicate(self):
        if self._client is None:
            try:
                import replicate
            except ImportError as exc:
                raise RuntimeError(
                    "the replicate package is not installed; run: pip install 'paprika-mcp[ai]'"
                ) from exc
            self._client = replicate.Client(api_token=self.api_token)
        return self._client

    def generate(self, name: str, description: str = "", custom_instructions: str = "") -> str:
        """Return the URL of a generated image. Raises on failure or timeout."""
        if not name or not name.strip():
            raise ValueError("recipe name is required to generate an image")
        prompt = build_prompt(name, description, custom_instructions)
        client = self._replicate()
        logger.info("generating image for %r", name)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(client.run, self.model, input={"prompt": prompt})
            try:
                output = future.result(timeout=self.timeout)
            except FutureTimeout as exc:
                raise RuntimeError(f"image generation timed out after {self.timeout}s") from exc
        return _output_url(output)


def _output_url(output) -> str:
    """Replicate returns a URL, a FileOutput, or a list of either."""
    if isinstance(output, list):
        if not output:
            raise RuntimeError("image generation returned no output")
        output = output[0]
    if isinstance(output, str):
        return output
    url = getattr(output, "url", None)
    if isinstance(url, str):
        return url
    raise RuntimeError(f"unexpected image generation output: {type(output).__name__}")
