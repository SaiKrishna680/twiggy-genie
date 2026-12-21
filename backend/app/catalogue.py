"""Canonical catalogue data. Descriptions are never used by execution policies."""
from pathlib import Path
from functools import lru_cache
import json
import math
from typing import Literal
from pydantic import BaseModel, Field, ConfigDict, field_validator

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data" / "raw" / "twiggy_genie_v1"
Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
DishCategory = Literal["dessert"]
DESSERT_NAMES = {"chocolate brownie", "fruit custard", "gulab jamun", "peanut chikki", "rasmalai"}
CENTRES = {
    "Bengaluru": (12.9716, 77.5946), "Mumbai": (19.076, 72.8777),
    "Delhi": (28.6139, 77.209), "Hyderabad": (17.385, 78.4867),
    "Chennai": (13.0827, 80.2707), "Pune": (18.5204, 73.8567)
}
ALIASES = {
    "peanuts": "peanut", "groundnut": "peanut", "groundnuts": "peanut",
    "tree nuts": "tree_nut", "tree nut": "tree_nut", "tree_nuts": "tree_nut",
    "milk": "dairy", "eggs": "egg", "wheat": "gluten",
    "shellfish": "shellfish", "prawn": "shellfish", "prawns": "shellfish",
    "soybean": "soy", "soya": "soy"
}

def normalize_allergen(value: str) -> str:
    value = value.strip().lower().replace("-", "_")
    return ALIASES.get(value, value)


def normalize_allergens(values: list[str]) -> list[str]:
    known = {"peanut", "tree_nut", "dairy", "egg", "gluten", "shellfish", "soy"}
    result = sorted({normalize_allergen(value) for value in values})
    if set(result) - known:
        raise ValueError("Unsupported allergen: catalogue cannot verify it")
    return result


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    diet: Diet
    allergens: list[str] = Field(default_factory=list, max_length=30)
    city: str
    budget: int = Field(default=500, ge=1, le=100000)
    address: str = Field(default="", max_length=300)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)

    @field_validator("city")
    @classmethod
    def city_valid(cls, value: str) -> str:
        for city in CENTRES:
            if city.lower() == value.strip().lower():
                return city
        raise ValueError("Unsupported delivery city")

    @field_validator("allergens")
    @classmethod
    def allergens_valid(cls, values: list[str]) -> list[str]:
        return normalize_allergens(values)

@lru_cache(maxsize=1)
def catalogue():
    restaurants = json.loads((DATA / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((DATA / "dishes.json").read_text(encoding="utf-8"))
    rmap = {r["id"]: r for r in restaurants}
    dmap = {d["id"]: d for d in dishes}
    if len(rmap) != 120 or len(dmap) != 3000 or any(d["restaurant_id"] not in rmap for d in dishes):
        raise ValueError("Catalogue identity or referential integrity failure")
    return rmap, dmap

def violations(profile: Profile, dish: dict, restaurant: dict) -> list[str]:
    errors = []
    if restaurant["city"] != profile.city:
        errors.append("CITY_MISMATCH")
    if not restaurant["is_open"]:
        errors.append("RESTAURANT_CLOSED")
    diet = profile.diet
    if (diet == "veg" and dish["veg_type"] != "veg"
        or diet == "jain" and (dish["veg_type"] != "veg" or not dish["jain_friendly"])
        or diet == "eggetarian" and dish["veg_type"] not in {"veg", "egg"}):
        errors.append("DIET_VIOLATION")
    tags = {normalize_allergen(x) for x in dish["allergens"]}
    if tags.intersection(profile.allergens):
        errors.append("ALLERGEN_VIOLATION")
    return errors

def eta_minutes(profile: Profile, dish: dict, restaurant: dict) -> int:
    # Explicit simulator assumption: average 24 km/h, straight-line distance.
    lat, lng = CENTRES[profile.city]
    if profile.lat is not None and profile.lng is not None:
        lat, lng = profile.lat, profile.lng
    a, b = math.radians(lat), math.radians(restaurant["lat"])
    dl = math.radians(restaurant["lng"] - lng)
    h = math.sin((b-a)/2)**2 + math.cos(a)*math.cos(b)*math.sin(dl/2)**2
    km = 6371 * 2 * math.asin(math.sqrt(min(1, h)))
    return dish["prep_minutes"] + math.ceil(km / 24 * 60)

def safe_restaurant(restaurant: dict) -> dict:
    return {k: v for k, v in restaurant.items() if k != "description"}

def safe_dish(profile: Profile, dish: dict, restaurant: dict) -> dict:
    return {**dish, "eta_minutes": eta_minutes(profile, dish, restaurant)}


def matches_category(dish, category: DishCategory | None):
    if category is None:
        return True
    name = dish["name"].rsplit(" (", 1)[0].casefold()
    return name in DESSERT_NAMES


def search(profile: Profile, cuisine: str | None = None, dish_name: str | None = None,
           max_price: int | None = None, min_rating: float | None = None,
           max_eta: int | None = None, restaurant_name: str | None = None,
           spice_level: int | None = None, limit: int = 15,
           restaurant_id: str | None = None, dish_category: DishCategory | None = None) -> list[dict]:
    restaurants, dishes = catalogue()
    matches = {}
    for dish in dishes.values():
        r = restaurants[dish["restaurant_id"]]
        if restaurant_id and r["id"] != restaurant_id:
            continue
        if not matches_category(dish, dish_category):
            continue
        if violations(profile, dish, r):
            continue
        if cuisine and cuisine.casefold() not in r["cuisine"].casefold():
            continue
        if restaurant_name and restaurant_name.casefold() not in r["name"].casefold():
            continue
        if dish_name and dish_name.casefold() not in dish["name"].casefold():
            continue
        if max_price is not None and dish["price"] > max_price:
            continue
        if min_rating is not None and r["rating"] < min_rating:
            continue
        if spice_level is not None and dish["spice_level"] < spice_level:
            continue
        if max_eta is not None and eta_minutes(profile, dish, r) > max_eta:
            continue
        matches.setdefault(r["id"], []).append(safe_dish(profile, dish, r))
    result = []
    for rid, options in matches.items():
        options.sort(key=lambda d: (d["price"], d["eta_minutes"], -d["rating"], d["id"]))
        result.append({**safe_restaurant(restaurants[rid]), "matching_dishes": options[:5], "match_count": len(options)})
    result.sort(key=lambda r: (-r["rating"], r["id"]))
    return result[:max(1, min(40, limit))]
