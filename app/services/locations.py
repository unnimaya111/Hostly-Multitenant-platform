"""Real geographical Country -> State/Region -> City hierarchy for company registration."""

# Curated, verified geographical data (zero synthetic or randomly generated entries).
LOCATION_HIERARCHY: dict[str, dict[str, tuple[str, ...]]] = {
    "India": {
        "Andhra Pradesh": ("Visakhapatnam", "Vijayawada", "Guntur", "Tirupati", "Kakinada"),
        "Arunachal Pradesh": ("Itanagar", "Naharlagun", "Pasighat", "Tawang"),
        "Assam": ("Guwahati", "Silchar", "Dibrugarh", "Jorhat", "Tezpur"),
        "Bihar": ("Patna", "Gaya", "Bhagalpur", "Muzaffarpur", "Darbhanga"),
        "Chhattisgarh": ("Raipur", "Bhilai", "Bilaspur", "Korba", "Durg"),
        "Goa": ("Panaji", "Margao", "Vasco da Gama", "Mapusa"),
        "Gujarat": ("Ahmedabad", "Surat", "Vadodara", "Rajkot", "Gandhinagar", "Bhavnagar"),
        "Haryana": ("Gurugram", "Faridabad", "Panipat", "Ambala", "Karnal", "Panchkula"),
        "Himachal Pradesh": ("Shimla", "Dharamshala", "Solan", "Mandi", "Kullu"),
        "Jharkhand": ("Ranchi", "Jamshedpur", "Dhanbad", "Bokaro", "Hazaribagh"),
        "Karnataka": ("Bengaluru", "Mysuru", "Mangaluru", "Hubballi", "Belagavi", "Udupi"),
        "Kerala": (
            "Kochi",
            "Thiruvananthapuram",
            "Kozhikode",
            "Thrissur",
            "Kannur",
            "Kollam",
            "Palakkad",
            "Kottayam",
            "Alappuzha",
            "Malappuram",
        ),
        "Madhya Pradesh": ("Bhopal", "Indore", "Jabalpur", "Gwalior", "Ujjain"),
        "Maharashtra": ("Mumbai", "Pune", "Nagpur", "Nashik", "Thane", "Aurangabad"),
        "Manipur": ("Imphal", "Thoubal", "Bishnupur"),
        "Meghalaya": ("Shillong", "Tura", "Jowai"),
        "Mizoram": ("Aizawl", "Lunglei", "Champhai"),
        "Nagaland": ("Kohima", "Dimapur", "Mokokchung"),
        "Odisha": ("Bhubaneswar", "Cuttack", "Rourkela", "Puri", "Sambalpur"),
        "Punjab": ("Chandigarh", "Ludhiana", "Amritsar", "Jalandhar", "Patiala", "Mohali"),
        "Rajasthan": ("Jaipur", "Jodhpur", "Udaipur", "Kota", "Ajmer", "Bikaner"),
        "Sikkim": ("Gangtok", "Namchi", "Gyalshing"),
        "Tamil Nadu": ("Chennai", "Coimbatore", "Madurai", "Tiruchirappalli", "Salem", "Vellore"),
        "Telangana": ("Hyderabad", "Warangal", "Nizamabad", "Karimnagar", "Khammam"),
        "Tripura": ("Agartala", "Udaipur", "Dharmanagar"),
        "Uttar Pradesh": ("Lucknow", "Noida", "Kanpur", "Varanasi", "Agra", "Prayagraj", "Ghaziabad"),
        "Uttarakhand": ("Dehradun", "Haridwar", "Haldwani", "Nainital", "Rishikesh"),
        "West Bengal": ("Kolkata", "Howrah", "Siliguri", "Durgapur", "Asansol"),
        "Andaman and Nicobar Islands": ("Port Blair",),
        "Chandigarh": ("Chandigarh",),
        "Dadra and Nagar Haveli and Daman and Diu": ("Daman", "Diu", "Silvassa"),
        "Delhi": ("New Delhi", "Delhi"),
        "Jammu and Kashmir": ("Srinagar", "Jammu", "Anantnag"),
        "Ladakh": ("Leh", "Kargil"),
        "Lakshadweep": ("Kavaratti",),
        "Puducherry": ("Puducherry", "Karaikal", "Mahe"),
    },
    "United States": {
        "California": ("Los Angeles", "San Francisco", "San Diego", "San Jose", "Sacramento"),
        "Florida": ("Miami", "Orlando", "Tampa", "Jacksonville"),
        "Illinois": ("Chicago", "Aurora", "Naperville", "Springfield"),
        "Massachusetts": ("Boston", "Cambridge", "Worcester"),
        "New York": ("New York City", "Buffalo", "Rochester", "Albany"),
        "Texas": ("Austin", "Dallas", "Houston", "San Antonio", "Fort Worth"),
        "Washington": ("Seattle", "Bellevue", "Tacoma", "Spokane"),
    },
    "United Kingdom": {
        "England": ("London", "Manchester", "Birmingham", "Leeds", "Bristol", "Liverpool"),
        "Scotland": ("Edinburgh", "Glasgow", "Aberdeen", "Dundee"),
        "Wales": ("Cardiff", "Swansea", "Newport"),
        "Northern Ireland": ("Belfast", "Derry", "Lisburn"),
    },
    "Canada": {
        "Alberta": ("Calgary", "Edmonton", "Red Deer"),
        "British Columbia": ("Vancouver", "Victoria", "Burnaby", "Surrey"),
        "Ontario": ("Toronto", "Ottawa", "Mississauga", "Waterloo"),
        "Quebec": ("Montreal", "Quebec City", "Laval"),
    },
    "Australia": {
        "New South Wales": ("Sydney", "Newcastle", "Wollongong"),
        "Queensland": ("Brisbane", "Gold Coast", "Sunshine Coast"),
        "Victoria": ("Melbourne", "Geelong", "Ballarat"),
        "Western Australia": ("Perth", "Fremantle"),
    },
    "United Arab Emirates": {
        "Abu Dhabi": ("Abu Dhabi", "Al Ain"),
        "Dubai": ("Dubai",),
        "Sharjah": ("Sharjah",),
        "Ajman": ("Ajman",),
    },
    "Singapore": {
        "Singapore": ("Singapore",),
    },
    "Germany": {
        "Bavaria": ("Munich", "Nuremberg", "Augsburg"),
        "Berlin": ("Berlin",),
        "Hamburg": ("Hamburg",),
        "Hesse": ("Frankfurt", "Wiesbaden"),
        "North Rhine-Westphalia": ("Cologne", "Dusseldorf", "Dortmund"),
    },
    "Ireland": {
        "Leinster": ("Dublin", "Kilkenny"),
        "Munster": ("Cork", "Limerick", "Waterford"),
        "Connacht": ("Galway", "Sligo"),
    },
    "Qatar": {
        "Doha": ("Doha",),
        "Al Rayyan": ("Al Rayyan",),
        "Al Wakrah": ("Al Wakrah",),
    },
    "Saudi Arabia": {
        "Riyadh": ("Riyadh",),
        "Makkah": ("Jeddah", "Makkah"),
        "Eastern Province": ("Dammam", "Al Khobar", "Jubail"),
    },
    "Malaysia": {
        "Kuala Lumpur": ("Kuala Lumpur",),
        "Selangor": ("Shah Alam", "Petaling Jaya", "Subang Jaya"),
        "Penang": ("George Town",),
        "Johor": ("Johor Bahru",),
    },
    "Japan": {
        "Tokyo": ("Tokyo",),
        "Osaka": ("Osaka", "Sakai"),
        "Kanagawa": ("Yokohama", "Kawasaki"),
    },
    "Netherlands": {
        "North Holland": ("Amsterdam", "Haarlem"),
        "South Holland": ("Rotterdam", "The Hague", "Leiden"),
        "Utrecht": ("Utrecht",),
    },
    "New Zealand": {
        "Auckland": ("Auckland",),
        "Wellington": ("Wellington",),
        "Canterbury": ("Christchurch",),
    },
}

_COUNTRY_NAMES: tuple[str, ...] = tuple(sorted(LOCATION_HIERARCHY.keys()))


def country_options() -> list[tuple[str, str]]:
    return [("", "Choose country…"), *((c, c) for c in _COUNTRY_NAMES)]


def states_for_country(country: str | None) -> list[str]:
    clean = (country or "").strip()
    states = LOCATION_HIERARCHY.get(clean)
    if not states:
        return []
    return list(states.keys())


def state_options(country: str | None) -> list[tuple[str, str]]:
    states = states_for_country(country)
    if not states:
        return [("", "Choose country first…")]
    return [("", "Choose state or region…"), *((s, s) for s in states)]


def cities_for_state(country: str | None, state: str | None) -> list[str]:
    c_clean = (country or "").strip()
    s_clean = (state or "").strip()
    states = LOCATION_HIERARCHY.get(c_clean)
    if not states:
        return []
    cities = states.get(s_clean)
    if not cities:
        return []
    return list(cities)


def city_options(country: str | None, state: str | None) -> list[tuple[str, str]]:
    cities = cities_for_state(country, state)
    if not cities:
        if (country or "").strip() and not (state or "").strip():
            return [("", "Choose state first…")]
        return [("", "Choose city…")]
    return [("", "Choose city…"), *((city, city) for city in cities)]


def validate_location(
    raw_country: str | None,
    raw_state: str | None,
    raw_city: str | None,
) -> tuple[tuple[str, str, str] | None, dict[str, str]]:
    """Verify Country -> State/Region -> City strictly belong together."""
    errors: dict[str, str] = {}
    country = (raw_country or "").strip()
    state = (raw_state or "").strip()
    city = (raw_city or "").strip()

    if not country:
        errors["country"] = "Country is required."
        return None, errors
    if country not in LOCATION_HIERARCHY:
        errors["country"] = "Select a valid country from the list."
        return None, errors

    states_map = LOCATION_HIERARCHY[country]
    if not state:
        errors["state_region"] = "State or region is required."
    elif state not in states_map:
        errors["state_region"] = "Select a state or region belonging to the chosen country."

    if "state_region" not in errors:
        valid_cities = states_map[state]
        if not city:
            errors["city"] = "City is required."
        elif city not in valid_cities:
            errors["city"] = "Select a city belonging to the chosen state or region."
    elif not city:
        errors["city"] = "City is required."

    if errors:
        return None, errors
    return (country, state, city), {}


COUNTRY_DEFAULT_TIMEZONES: dict[str, tuple[str, ...]] = {
    "India": ("Asia/Kolkata",),
    "United States": (
        "America/New_York",
        "America/Chicago",
        "America/Denver",
        "America/Los_Angeles",
        "America/Phoenix",
        "America/Anchorage",
        "Pacific/Honolulu",
    ),
    "United Kingdom": ("Europe/London",),
    "Canada": ("America/Toronto", "America/Vancouver", "America/Halifax", "America/St_Johns"),
    "Australia": ("Australia/Sydney", "Australia/Melbourne", "Australia/Brisbane", "Australia/Adelaide", "Australia/Perth"),
    "United Arab Emirates": ("Asia/Dubai",),
    "Singapore": ("Asia/Singapore",),
    "Germany": ("Europe/Berlin", "Europe/Paris"),
    "Ireland": ("Europe/Dublin", "Europe/London"),
    "Qatar": ("Asia/Qatar",),
    "Saudi Arabia": ("Asia/Riyadh",),
    "Malaysia": ("Asia/Kuala_Lumpur",),
    "Japan": ("Asia/Tokyo",),
}


def default_timezone_for_country(country: str | None) -> str | None:
    """Return the primary canonical IANA timezone matching a supported country."""
    zones = COUNTRY_DEFAULT_TIMEZONES.get((country or "").strip())
    return zones[0] if zones else None


def timezone_country_mismatch_notice(company, *, country: str | None = None) -> str | None:
    """Return a gentle notice when saved timezone appears inconsistent with the company's country."""
    stored_tz = (getattr(company, "timezone", None) or "").strip()
    comp_country = (country or (company.application.country if getattr(company, "application", None) else "") or "").strip()
    if not stored_tz or not comp_country:
        return None
    expected = COUNTRY_DEFAULT_TIMEZONES.get(comp_country)
    if not expected:
        return None
    if stored_tz not in expected:
        rec = expected[0]
        return (
            f"Your company country is {comp_country}, while the saved time zone is {stored_tz}. "
            f"If your office operates in {comp_country}, update it to {rec} below or click Use my device time zone."
        )
    return None
