"""Ground broad meal orders in the requested diet or catalogue category."""

import re


MEAL = re.compile(r"\bjain\s+(?:food|meal|lunch|dinner|breakfast)\b")
DESSERT = re.compile(r"\bdesserts?\b")
REQUEST = re.compile(r"^(?:please\s+)?(?:order|find\s+me|get\s+me|bring\s+me|i\s+(?:want|need|would like)|can you (?:order|find|get))\b")
BARE_MEAL = re.compile(r"^(?:(?:a|an|one|some|light|quick|vegetarian|veg|jain)\s+)*(?:jain\s+(?:food|meal|lunch|dinner|breakfast)|desserts?)\b")
NEGATED_MEAL = re.compile(r"\b(?:no|avoid|without|don.t|do not|never)\s+(?:order\s+)?(?:any\s+|a\s+)?(?:jain|desserts?)\b")
PRICE = re.compile(r"\b(under|below|less than|up to|at most)\s*(?:₹\s*|rs\.?\s*|inr\s*)?([0-9][0-9,]*)\b(?!\s*(?:minutes?|mins?|hours?)\b)")
NO_GLUTEN = re.compile(r"\b(?:gluten[- ]free|(?:without|no)\s+gluten)\b")
GENERIC_WORDS = {
    "a", "an", "one", "some", "light", "quick", "jain", "vegetarian", "veg", "gluten", "free",
    "food", "meal", "lunch", "dinner", "breakfast", "dessert", "desserts",
}


def normalize_meal(intent, message):
    """Treat an explicit meal class as sufficient to choose an eligible dish."""
    text = message.casefold().strip()
    if (
        intent.action not in {"plan", "clarify"}
        or not (REQUEST.match(text) or BARE_MEAL.match(text))
        or NEGATED_MEAL.search(text)
    ):
        return intent
    jain = bool(MEAL.search(text))
    dessert = bool(DESSERT.search(text))
    if not (jain or dessert):
        return intent

    name = intent.dish_name
    if name and (name.casefold() not in text or set(re.findall(r"[a-z]+", name.casefold())) <= GENERIC_WORDS):
        name = None
    updates = {"action": "plan", "dish_name": name, "question": None}
    if jain:
        updates["diet"] = "jain"
    if dessert:
        updates["dish_category"] = "dessert"
    if NO_GLUTEN.search(text):
        updates["excluded_allergens"] = sorted(set(intent.excluded_allergens or []) | {"gluten"})
    price = PRICE.search(text)
    if price:
        limit = int(price.group(2).replace(",", ""))
        if price.group(1) in {"under", "below", "less than"}:
            limit -= 1
        if 1 <= limit <= 100000:
            updates["max_total_price"] = limit
    return intent.model_copy(update=updates)
