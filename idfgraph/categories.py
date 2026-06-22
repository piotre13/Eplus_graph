"""Map EnergyPlus object types to high-level categories.

Categories drive the sidebar filter and node coloring. Geometry is the
dominant (and noisiest) category, so it is hidden by default in the UI.

Rules are checked in order; first match wins. Matching is done on the
lowercased object type, by prefix or substring.
"""

from __future__ import annotations

# (category, [type-prefixes / substrings], match_mode)
# match_mode: "prefix" matches start of type; "contains" matches anywhere.
_RULES: list[tuple[str, list[str], str]] = [
    ("Geometry", [
        "buildingsurface", "fenestrationsurface", "shading",
        "wall:", "roof", "floor:", "ceiling", "window", "door",
        "globalgeometryrules", "zonelist", "zonegroup",
        "internalmass", "surface:", "vertex",
    ], "prefix"),
    ("Zones", [
        "zone,", "zone", "spacetype", "space", "zoneproperty",
    ], "exact_or_prefix"),
    ("HVAC", [
        "coil", "fan", "pump", "boiler", "chiller", "cooling", "heating",
        "airloophvac", "airterminal", "zonehvac", "branch", "connector",
        "pipe", "node", "nodelist", "outdoorair", "plantloop",
        "condenserloop", "plantequipment", "condenserequipment",
        "setpointmanager", "availabilitymanager", "controller",
        "sizing:", "thermostat", "zonecontrol", "watertotap",
        "evaporativecooler", "humidifier", "heatexchanger", "cooledbeam",
        "headeredpumps", "temperingvalve", "loadprofile", "plantcomponent",
        "unitary", "ahu", "fluidcooler", "coolingtower", "groundheat",
        "energymanagementsystem", "ems", "watercoils", "ductwork",
    ], "prefix"),
    ("Loads", [
        "people", "lights", "electricequipment", "gasequipment",
        "otherequipment", "hotwaterequipment", "steamequipment",
        "zoneinfiltration", "zoneventilation", "zonemixing",
        "zonecrossmixing", "designspecification", "exterior:lights",
        "exterior:fuelequipment", "daylighting",
    ], "prefix"),
    ("Constructions", [
        "material", "construction", "windowmaterial", "windowproperty",
        "windowglazing", "windowgap", "windowshadingcontrol", "shadingcontrol",
    ], "prefix"),
    ("Schedules", [
        "schedule", "scheduletypelimits",
    ], "prefix"),
    ("Output", [
        "output", "meter", "outputcontrol", "report",
    ], "prefix"),
    ("Simulation", [
        "version", "simulationcontrol", "building", "site:", "runperiod",
        "timestep", "convergencelimits", "shadowcalculation",
        "surfaceconvectionalgorithm", "heatbalancealgorithm",
        "sizingperiod", "location", "weatherproperty", "runperiodcontrol",
        "groundtemperature", "groundreflectance", "compliance",
    ], "prefix"),
    ("Interface", [
        "externalinterface", "fmu",
    ], "prefix"),
    ("Curves", [
        "curve", "table", "fluidproperties",
    ], "prefix"),
]

# Order used by the UI legend / sidebar.
CATEGORY_ORDER = [
    "Simulation", "Zones", "HVAC", "Loads", "Schedules",
    "Constructions", "Curves", "Output", "Interface",
    "Geometry", "Connection", "Other",
]

# Categories hidden by default in the UI (noise reduction).
DEFAULT_HIDDEN = ["Geometry", "Output"]

# Stable node shape per category (Cytoscape shape names; the frontend also
# renders a matching CSS swatch in the legend).
CATEGORY_SHAPES = {
    "Simulation":    "round-rectangle",
    "Zones":         "hexagon",
    "HVAC":          "ellipse",
    "Loads":         "triangle",
    "Schedules":     "tag",
    "Constructions": "rectangle",
    "Curves":        "rhomboid",
    "Output":        "octagon",
    "Interface":     "vee",
    "Geometry":      "pentagon",
    "Connection":    "diamond",
    "Other":         "ellipse",
}

# Stable color per category (used by the frontend).
CATEGORY_COLORS = {
    "Simulation":    "#8d99ae",
    "Zones":         "#2a9d8f",
    "HVAC":          "#e63946",
    "Loads":         "#f4a261",
    "Schedules":     "#9b5de5",
    "Constructions": "#a47148",
    "Curves":        "#577590",
    "Output":        "#adb5bd",
    "Interface":     "#00b4d8",
    "Geometry":      "#6c757d",
    "Connection":    "#ffd166",
    "Other":         "#ced4da",
}


def categorize(obj_type: str) -> str:
    t = obj_type.strip().lower()
    for cat, patterns, mode in _RULES:
        for p in patterns:
            if mode == "prefix" and t.startswith(p):
                return cat
            if mode == "contains" and p in t:
                return cat
            if mode == "exact_or_prefix":
                base = p.rstrip(",")
                if t == base or t.startswith(base + ":"):
                    return cat
    return "Other"
