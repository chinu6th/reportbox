"""Approximate map positions (latitude, longitude) for country and world-region names.

Used by the ``map`` chart when the result has no latitude / longitude columns. Points are centroids,
good enough for a dot map; they are not boundaries, so no filled (choropleth) areas are drawn.
Names match case-insensitively; ISO 3166 alpha-2 and alpha-3 codes are accepted for countries.
"""
from __future__ import annotations

# name: (lat, lon, alpha-2, alpha-3)
COUNTRIES: dict[str, tuple[float, float, str, str]] = {
    "Argentina": (-34.0, -64.0, "AR", "ARG"), "Australia": (-25.3, 133.8, "AU", "AUS"),
    "Austria": (47.5, 14.6, "AT", "AUT"), "Bahrain": (26.0, 50.6, "BH", "BHR"),
    "Belgium": (50.5, 4.5, "BE", "BEL"), "Brazil": (-10.8, -52.9, "BR", "BRA"),
    "Bulgaria": (42.7, 25.5, "BG", "BGR"), "Canada": (56.1, -106.3, "CA", "CAN"),
    "Chile": (-35.7, -71.5, "CL", "CHL"), "China": (35.9, 104.2, "CN", "CHN"),
    "Colombia": (4.6, -74.3, "CO", "COL"), "Croatia": (45.1, 15.2, "HR", "HRV"),
    "Cyprus": (35.1, 33.4, "CY", "CYP"), "Czech Republic": (49.8, 15.5, "CZ", "CZE"),
    "Denmark": (56.3, 9.5, "DK", "DNK"), "Egypt": (26.8, 30.8, "EG", "EGY"),
    "Estonia": (58.6, 25.0, "EE", "EST"), "Finland": (61.9, 25.7, "FI", "FIN"),
    "France": (46.2, 2.2, "FR", "FRA"), "Germany": (51.2, 10.5, "DE", "DEU"),
    "Greece": (39.1, 21.8, "GR", "GRC"), "Hong Kong": (22.3, 114.2, "HK", "HKG"),
    "Hungary": (47.2, 19.5, "HU", "HUN"), "Iceland": (64.9, -19.0, "IS", "ISL"),
    "India": (20.6, 79.0, "IN", "IND"), "Indonesia": (-0.8, 113.9, "ID", "IDN"),
    "Ireland": (53.4, -8.2, "IE", "IRL"), "Israel": (31.0, 34.9, "IL", "ISR"),
    "Italy": (41.9, 12.6, "IT", "ITA"), "Japan": (36.2, 138.3, "JP", "JPN"),
    "Kenya": (-0.0, 37.9, "KE", "KEN"), "Kuwait": (29.3, 47.5, "KW", "KWT"),
    "Latvia": (56.9, 24.6, "LV", "LVA"), "Lebanon": (33.9, 35.9, "LB", "LBN"),
    "Liechtenstein": (47.2, 9.6, "LI", "LIE"), "Lithuania": (55.2, 23.9, "LT", "LTU"),
    "Luxembourg": (49.8, 6.1, "LU", "LUX"), "Malaysia": (4.2, 102.0, "MY", "MYS"),
    "Malta": (35.9, 14.4, "MT", "MLT"), "Mexico": (23.6, -102.6, "MX", "MEX"),
    "Monaco": (43.7, 7.4, "MC", "MCO"), "Morocco": (31.8, -7.1, "MA", "MAR"),
    "Netherlands": (52.1, 5.3, "NL", "NLD"), "New Zealand": (-40.9, 174.9, "NZ", "NZL"),
    "Nigeria": (9.1, 8.7, "NG", "NGA"), "Norway": (60.5, 8.5, "NO", "NOR"),
    "Oman": (21.5, 55.9, "OM", "OMN"), "Pakistan": (30.4, 69.3, "PK", "PAK"),
    "Peru": (-9.2, -75.0, "PE", "PER"), "Philippines": (12.9, 121.8, "PH", "PHL"),
    "Poland": (51.9, 19.1, "PL", "POL"), "Portugal": (39.4, -8.2, "PT", "PRT"),
    "Qatar": (25.4, 51.2, "QA", "QAT"), "Romania": (45.9, 25.0, "RO", "ROU"),
    "Russia": (61.5, 105.3, "RU", "RUS"), "Saudi Arabia": (23.9, 45.1, "SA", "SAU"),
    "Singapore": (1.35, 103.8, "SG", "SGP"), "Slovakia": (48.7, 19.7, "SK", "SVK"),
    "Slovenia": (46.2, 14.8, "SI", "SVN"), "South Africa": (-30.6, 22.9, "ZA", "ZAF"),
    "South Korea": (35.9, 127.8, "KR", "KOR"), "Spain": (40.5, -3.7, "ES", "ESP"),
    "Sri Lanka": (7.9, 80.8, "LK", "LKA"), "Sweden": (60.1, 18.6, "SE", "SWE"),
    "Switzerland": (46.8, 8.2, "CH", "CHE"), "Taiwan": (23.7, 121.0, "TW", "TWN"),
    "Thailand": (15.9, 100.99, "TH", "THA"), "Turkey": (39.0, 35.2, "TR", "TUR"),
    "Ukraine": (48.4, 31.2, "UA", "UKR"), "United Arab Emirates": (23.4, 53.8, "AE", "ARE"),
    "United Kingdom": (55.4, -3.4, "GB", "GBR"), "United States": (37.1, -95.7, "US", "USA"),
    "Uruguay": (-32.5, -55.8, "UY", "URY"), "Vietnam": (14.1, 108.3, "VN", "VNM"),
}
ALIASES = {
    "uk": "United Kingdom", "great britain": "United Kingdom", "britain": "United Kingdom",
    "england": "United Kingdom", "usa": "United States", "us": "United States", "u.s.": "United States",
    "united states of america": "United States", "america": "United States", "uae": "United Arab Emirates",
    "korea": "South Korea", "republic of korea": "South Korea", "czechia": "Czech Republic",
    "holland": "Netherlands", "the netherlands": "Netherlands", "russian federation": "Russia",
    "turkiye": "Turkey", "viet nam": "Vietnam", "hongkong": "Hong Kong", "hong kong sar": "Hong Kong",
}
# world regions and continents, as banks and sales teams name them
REGIONS: dict[str, tuple[float, float]] = {
    "emea": (30.0, 15.0), "europe": (50.0, 10.0), "western europe": (48.0, 4.0), "eastern europe": (50.0, 25.0),
    "northern europe": (60.0, 15.0), "southern europe": (41.0, 12.0), "middle east": (27.0, 45.0),
    "mena": (27.0, 30.0), "africa": (2.0, 20.0), "apac": (15.0, 110.0), "asia pacific": (15.0, 110.0),
    "asia": (30.0, 100.0), "east asia": (35.0, 120.0), "south asia": (22.0, 78.0),
    "southeast asia": (5.0, 110.0), "oceania": (-25.0, 140.0), "americas": (15.0, -85.0),
    "north america": (45.0, -100.0), "latin america": (-10.0, -65.0), "latam": (-10.0, -65.0),
    "south america": (-15.0, -60.0), "central america": (14.0, -87.0), "caribbean": (18.0, -72.0),
}


def _index() -> dict[str, tuple[float, float]]:
    index = {name.lower(): (lat, lon) for name, (lat, lon) in REGIONS.items()}
    for name, (lat, lon, iso2, iso3) in COUNTRIES.items():
        for key in (name, iso2, iso3):
            index[key.lower()] = (lat, lon)
    for alias, name in ALIASES.items():
        index[alias] = COUNTRIES[name][:2]
    return index


INDEX = _index()


def locate(name: object) -> tuple[float, float] | None:
    """(lat, lon) of a country or region name / ISO code, or None when it is not known."""
    if not isinstance(name, str):
        return None
    return INDEX.get(" ".join(name.replace("_", " ").split()).lower())
