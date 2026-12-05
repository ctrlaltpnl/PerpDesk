# Draws four original anime-style profile pictures (SVG) for the alert-toast promo. No outside art is used.
SKIN, SKIN_SH, LINE = "#f7e4d9", "#eacabb", "#1b1b1f"
FACE = "M30 42 C30 64 40 74 50 76 C60 74 70 64 70 42 C70 28 30 28 30 42 Z"
HAIR_BACK = {
  "long":  "M23 44 C19 14 81 14 77 44 L82 96 L66 90 L63 62 L37 62 L34 90 L18 96 Z",
  "short": "M25 50 C18 14 82 14 75 50 L72 40 L28 40 Z",
  "spiky": "M24 50 L16 30 L28 28 L24 12 L40 20 L46 6 L56 18 L68 8 L70 24 L84 24 L76 50 L72 40 L28 40 Z",
}
BANGS = {
  "spiky":    "M26 48 C24 17 76 17 74 48 L69 38 L64 50 L58 37 L52 49 L46 36 L41 50 L36 38 L31 51 Z",
  "straight": "M27 48 C24 17 76 17 73 48 L67 44 L61 48 L55 43.5 L49 48 L43 43.5 L37 48 Z",
  "swept":    "M26 50 C23 16 77 16 74 46 L70 40 L60 47 L64 38 L50 46 L54 37 L40 48 L43 39 L32 50 Z",
}
def eye(cx, iris):
    return f'''<ellipse cx="{cx}" cy="53" rx="5.6" ry="6.6" fill="#fff"/>
<ellipse cx="{cx}" cy="54" rx="4.2" ry="5.6" fill="{iris}"/>
<ellipse cx="{cx}" cy="55" rx="2.2" ry="3.2" fill="{LINE}"/>
<circle cx="{cx-1.6}" cy="51.2" r="1.7" fill="#fff"/><circle cx="{cx+1.8}" cy="57" r=".8" fill="#fff"/>
<path d="M{cx-6.4} 48.6 Q{cx} 44.4 {cx+6.4} 48.6" stroke="{LINE}" stroke-width="2.4" fill="none" stroke-linecap="round"/>'''
def pfp(name, bg, hair, hair_dark, back, bangs, iris, shirt, extra=""):
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
<defs><clipPath id="c"><circle cx="50" cy="50" r="50"/></clipPath></defs>
<g clip-path="url(#c)">
<rect width="100" height="100" fill="{bg}"/>
<path d="{HAIR_BACK[back]}" fill="{hair_dark}"/>
<rect x="44" y="68" width="12" height="16" fill="{SKIN_SH}"/>
<path d="M14 104 C16 88 32 82 50 82 C68 82 84 88 86 104 Z" fill="{shirt}"/>
<path d="M44 82 L50 90 L56 82" fill="none" stroke="#ffffff22" stroke-width="2"/>
<path d="{FACE}" fill="{SKIN}"/>
<ellipse cx="36.5" cy="61.5" rx="3.6" ry="1.8" fill="#ff9aa8" opacity=".45"/>
<ellipse cx="63.5" cy="61.5" rx="3.6" ry="1.8" fill="#ff9aa8" opacity=".45"/>
{eye(41, iris)}{eye(59, iris)}
<path d="M36 43.5 Q41 41.5 46 43" stroke="{hair_dark}" stroke-width="1.5" fill="none" stroke-linecap="round"/>
<path d="M54 43 Q59 41.5 64 43.5" stroke="{hair_dark}" stroke-width="1.5" fill="none" stroke-linecap="round"/>
<path d="M47.5 65.5 Q50 67.2 52.5 65.5" stroke="#a5605f" stroke-width="1.4" fill="none" stroke-linecap="round"/>
<path d="M29 40 C26 54 27 63 30 72 L34.5 57 L34 42 Z" fill="{hair}"/><path d="M71 40 C74 54 73 63 70 72 L65.5 57 L66 42 Z" fill="{hair}"/>
<path d="{BANGS[bangs]}" fill="{hair}"/>
{extra}
</g></svg>'''
    open(name, "w", encoding="utf-8").write(svg)

pfp("pfp-a.svg", "#a9dcec", "#f4f6f8", "#c9d0d6", "spiky", "spiky", "#3d8fb8", "#15171a")
pfp("pfp-b.svg", "#e9eef1", "#22252b", "#121418", "long", "straight", "#6cbfe0", "#2a2e34")
pfp("pfp-c.svg", "#15181b", "#9fd6ea", "#6fb3cc", "short", "swept", "#24557d", "#e9eef1")
pfp("pfp-d.svg", "#2b3035", "#b9bec4", "#8e949a", "long", "spiky", "#a9dcec", "#0d0f11",
    extra='<path d="M24 50 C22 18 78 18 76 50" stroke="#0d0f11" stroke-width="5" fill="none"/>'
          '<rect x="19" y="44" width="10" height="16" rx="4" fill="#0d0f11"/><rect x="71" y="44" width="10" height="16" rx="4" fill="#0d0f11"/>'
          '<rect x="21" y="47" width="3" height="10" rx="1.5" fill="#a9dcec"/><rect x="76" y="47" width="3" height="10" rx="1.5" fill="#a9dcec"/>')
print("ok")
