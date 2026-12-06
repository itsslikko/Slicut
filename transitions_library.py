# slicut/transitions_library.py

TRANSITION_CATEGORIES = [
    "All",
    "Velocity & Whip",
    "Fades & Dissolves",
    "Directional Wipes",
    "Slides & Smooth Moves",
    "Covers & Reveals",
    "Shapes & Iris",
    "Slices, Glitch & Motion",
]

TRANSITIONS_CATALOG = [
    # --- Car & Velocity Edits (6) ---
    {"name": "Whip Pan Left", "category": "Velocity & Whip", "xfade": "smoothleft", "kind": "whipleft"},
    {"name": "Whip Pan Right", "category": "Velocity & Whip", "xfade": "smoothright", "kind": "whipright"},
    {"name": "Whip Pan Up", "category": "Velocity & Whip", "xfade": "smoothup", "kind": "whipup"},
    {"name": "Whip Pan Down", "category": "Velocity & Whip", "xfade": "smoothdown", "kind": "whipdown"},
    {"name": "Zoom-In Blur Punch", "category": "Velocity & Whip", "xfade": "zoomin", "kind": "zoomblur"},
    {"name": "Flash Cut Hit", "category": "Velocity & Whip", "xfade": "fadewhite", "kind": "flashcut"},

    # --- Fades & Dissolves (7) ---
    {"name": "Cross Dissolve", "category": "Fades & Dissolves", "xfade": "fade", "kind": "fade"},
    {"name": "Dip to Black", "category": "Fades & Dissolves", "xfade": "fadeblack", "kind": "fadeblack"},
    {"name": "Flash White", "category": "Fades & Dissolves", "xfade": "fadewhite", "kind": "fadewhite"},
    {"name": "Fade Grays", "category": "Fades & Dissolves", "xfade": "fadegrays", "kind": "fadegrays"},
    {"name": "Distance Blend", "category": "Fades & Dissolves", "xfade": "distance", "kind": "distance"},
    {"name": "Pixelize Dissolve", "category": "Fades & Dissolves", "xfade": "pixelize", "kind": "pixelize"},
    {"name": "Additive Glow Fade", "category": "Fades & Dissolves", "xfade": "dissolve", "kind": "glowfade"},

    # --- Directional Wipes (10) ---
    {"name": "Wipe Left", "category": "Directional Wipes", "xfade": "wipeleft", "kind": "wipeleft"},
    {"name": "Wipe Right", "category": "Directional Wipes", "xfade": "wiperight", "kind": "wiperight"},
    {"name": "Wipe Up", "category": "Directional Wipes", "xfade": "wipeup", "kind": "wipeup"},
    {"name": "Wipe Down", "category": "Directional Wipes", "xfade": "wipedown", "kind": "wipedown"},
    {"name": "Wipe Top-Left", "category": "Directional Wipes", "xfade": "wipetl", "kind": "wipetl"},
    {"name": "Wipe Top-Right", "category": "Directional Wipes", "xfade": "wipetr", "kind": "wipetr"},
    {"name": "Wipe Bottom-Left", "category": "Directional Wipes", "xfade": "wipebl", "kind": "wipebl"},
    {"name": "Wipe Bottom-Right", "category": "Directional Wipes", "xfade": "wipebr", "kind": "wipebr"},
    {"name": "Barn Door Horizontal", "category": "Directional Wipes", "xfade": "horzopen", "kind": "horzopen"},
    {"name": "Barn Door Vertical", "category": "Directional Wipes", "xfade": "vertopen", "kind": "vertopen"},

    # --- Slides & Smooth Moves (8) ---
    {"name": "Slide Left", "category": "Slides & Smooth Moves", "xfade": "slideleft", "kind": "slideleft"},
    {"name": "Slide Right", "category": "Slides & Smooth Moves", "xfade": "slideright", "kind": "slideright"},
    {"name": "Slide Up", "category": "Slides & Smooth Moves", "xfade": "slideup", "kind": "slideup"},
    {"name": "Slide Down", "category": "Slides & Smooth Moves", "xfade": "slidedown", "kind": "slidedown"},
    {"name": "Smooth Left", "category": "Slides & Smooth Moves", "xfade": "smoothleft", "kind": "smoothleft"},
    {"name": "Smooth Right", "category": "Slides & Smooth Moves", "xfade": "smoothright", "kind": "smoothright"},
    {"name": "Smooth Up", "category": "Slides & Smooth Moves", "xfade": "smoothup", "kind": "smoothup"},
    {"name": "Smooth Down", "category": "Slides & Smooth Moves", "xfade": "smoothdown", "kind": "smoothdown"},

    # --- Covers & Reveals (8) ---
    {"name": "Cover Left", "category": "Covers & Reveals", "xfade": "coverleft", "kind": "coverleft"},
    {"name": "Cover Right", "category": "Covers & Reveals", "xfade": "coverright", "kind": "coverright"},
    {"name": "Cover Up", "category": "Covers & Reveals", "xfade": "coverup", "kind": "coverup"},
    {"name": "Cover Down", "category": "Covers & Reveals", "xfade": "coverdown", "kind": "coverdown"},
    {"name": "Reveal Left", "category": "Covers & Reveals", "xfade": "revealleft", "kind": "revealleft"},
    {"name": "Reveal Right", "category": "Covers & Reveals", "xfade": "revealright", "kind": "revealright"},
    {"name": "Reveal Up", "category": "Covers & Reveals", "xfade": "revealup", "kind": "revealup"},
    {"name": "Reveal Down", "category": "Covers & Reveals", "xfade": "revealdown", "kind": "revealdown"},

    # --- Shapes & Iris (9) ---
    {"name": "Circle Iris Open", "category": "Shapes & Iris", "xfade": "circleopen", "kind": "circleopen"},
    {"name": "Circle Iris Close", "category": "Shapes & Iris", "xfade": "circleclose", "kind": "circleclose"},
    {"name": "Circle Crop", "category": "Shapes & Iris", "xfade": "circlecrop", "kind": "circlecrop"},
    {"name": "Rect Crop", "category": "Shapes & Iris", "xfade": "rectcrop", "kind": "rectcrop"},
    {"name": "Diagonal Top-Left", "category": "Shapes & Iris", "xfade": "diagtl", "kind": "diagtl"},
    {"name": "Diagonal Top-Right", "category": "Shapes & Iris", "xfade": "diagtr", "kind": "diagtr"},
    {"name": "Diagonal Bottom-Left", "category": "Shapes & Iris", "xfade": "diagbl", "kind": "diagbl"},
    {"name": "Diagonal Bottom-Right", "category": "Shapes & Iris", "xfade": "diagbr", "kind": "diagbr"},
    {"name": "Radial Clock Sweep", "category": "Shapes & Iris", "xfade": "radial", "kind": "radial"},

    # --- Slices, Glitch & Motion (10) ---
    {"name": "Horizontal Left Slice", "category": "Slices, Glitch & Motion", "xfade": "hlslice", "kind": "hlslice"},
    {"name": "Horizontal Right Slice", "category": "Slices, Glitch & Motion", "xfade": "hrslice", "kind": "hrslice"},
    {"name": "Vertical Up Slice", "category": "Slices, Glitch & Motion", "xfade": "vuslice", "kind": "vuslice"},
    {"name": "Vertical Down Slice", "category": "Slices, Glitch & Motion", "xfade": "vdslice", "kind": "vdslice"},
    {"name": "Squeeze Horizontal", "category": "Slices, Glitch & Motion", "xfade": "squeezeh", "kind": "squeezeh"},
    {"name": "Squeeze Vertical", "category": "Slices, Glitch & Motion", "xfade": "squeezev", "kind": "squeezev"},
    {"name": "Zoom In Punch", "category": "Slices, Glitch & Motion", "xfade": "zoomin", "kind": "zoomin"},
    {"name": "Zoom Out Drop", "category": "Slices, Glitch & Motion", "xfade": "zoomin", "kind": "zoomout"},
    {"name": "Horizontal Blur Whip", "category": "Slices, Glitch & Motion", "xfade": "hblur", "kind": "hblur"},
    {"name": "Glitch Tear", "category": "Slices, Glitch & Motion", "xfade": "hlwind", "kind": "glitch"},
]

TRANSITION_NAMES = ["None"] + [t["name"] for t in TRANSITIONS_CATALOG]
TRANSITION_BY_NAME = {t["name"]: t for t in TRANSITIONS_CATALOG}
