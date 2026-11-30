// Color themes for the desktop and its own apps (Books, Files, Qwen, Ninja, Terminal, Keybinds). Pick one in Display.
// Each page loads this file first, so it opens in the right colors, and an open window changes the moment you pick
// another theme. The choice is kept on each device. "lime" is the main accent and "pink" the second one; the names
// come from the original Crimson Terminal look.
const THEMES = [
  { id: "crimson-terminal", name: "Crimson Terminal", dark: true, bg: "#0c0d0c", paper: "#161816", soft: "#1f211e", line: "#2f322d", grey: "#959a91", ink: "#f1f3ec", lime: "#d7f21e", pink: "#ff2d7a", violet: "#7b5cff", onAccent: "#0d0d0d" },
  { id: "crimson-red", name: "Crimson Red", dark: true, bg: "#0f0607", paper: "#1a0b0d", soft: "#261216", line: "#401c22", grey: "#b0939a", ink: "#fbeef0", lime: "#e8243c", pink: "#ffb0bf", violet: "#ff6b3d", onAccent: "#fff4f5" },
  { id: "paper-light", name: "Paper Light", dark: false, bg: "#ecebe4", paper: "#fbfaf6", soft: "#e2e0d6", line: "#c9c6b9", grey: "#5f5d55", ink: "#141413", lime: "#ff2d7a", pink: "#6a4cff", violet: "#0f8f6b", onAccent: "#ffffff" },
  { id: "gruvbox-dark", name: "Gruvbox Dark", dark: true, bg: "#1d2021", paper: "#282828", soft: "#32302f", line: "#504945", grey: "#a89984", ink: "#ebdbb2", lime: "#fabd2f", pink: "#fb4934", violet: "#83a598", onAccent: "#1d2021" },
  { id: "gruvbox-light", name: "Gruvbox Light", dark: false, bg: "#f2e5bc", paper: "#fbf1c7", soft: "#ebdbb2", line: "#d5c4a1", grey: "#665c54", ink: "#3c3836", lime: "#af3a03", pink: "#076678", violet: "#8f3f71", onAccent: "#fbf1c7" },
  { id: "tokyo-night", name: "Tokyo Night", dark: true, bg: "#13141c", paper: "#1a1b26", soft: "#24283b", line: "#3b4261", grey: "#828bb8", ink: "#c0caf5", lime: "#7aa2f7", pink: "#bb9af7", violet: "#f7768e", onAccent: "#13141c" },
  { id: "dracula", name: "Dracula", dark: true, bg: "#191a21", paper: "#282a36", soft: "#343746", line: "#44475a", grey: "#9aa0c3", ink: "#f8f8f2", lime: "#50fa7b", pink: "#ff79c6", violet: "#bd93f9", onAccent: "#191a21" },
  { id: "nord", name: "Nord", dark: true, bg: "#242933", paper: "#2e3440", soft: "#3b4252", line: "#4c566a", grey: "#a3acbd", ink: "#eceff4", lime: "#88c0d0", pink: "#bf616a", violet: "#b48ead", onAccent: "#242933" },
  { id: "catppuccin", name: "Catppuccin", dark: true, bg: "#11111b", paper: "#1e1e2e", soft: "#313244", line: "#45475a", grey: "#9399b2", ink: "#cdd6f4", lime: "#cba6f7", pink: "#f38ba8", violet: "#89b4fa", onAccent: "#11111b" },
  { id: "synthwave", name: "Synthwave", dark: true, bg: "#140b25", paper: "#1e1236", soft: "#2a1a4a", line: "#45306e", grey: "#a796cf", ink: "#fdf3ff", lime: "#ffd319", pink: "#ff2bd6", violet: "#2de2e6", onAccent: "#140b25" },
  { id: "matrix", name: "Matrix", dark: true, bg: "#020a03", paper: "#061208", soft: "#0b1d0f", line: "#17391e", grey: "#6fb07b", ink: "#c3ffcd", lime: "#39ff14", pink: "#00e0a4", violet: "#9cff57", onAccent: "#020a03" },
];
const THEME_KEY = "desk-theme";
function currentTheme() {
  let id = null;
  try { id = localStorage.getItem(THEME_KEY); } catch { /* storage blocked: the default look */ }
  return THEMES.find((t) => t.id === id) || THEMES[0];
}
function applyTheme(theme = currentTheme()) {
  const root = document.documentElement.style;
  const vars = { bg: theme.bg, paper: theme.paper, soft: theme.soft, line: theme.line, grey: theme.grey, ink: theme.ink, lime: theme.lime, pink: theme.pink, violet: theme.violet, "on-accent": theme.onAccent };
  for (const [name, value] of Object.entries(vars)) root.setProperty(`--${name}`, value);
  root.setProperty("color-scheme", theme.dark ? "dark" : "light");
  document.documentElement.dataset.theme = theme.id;
  document.documentElement.dataset.themeMode = theme.dark ? "dark" : "light";
}
function setTheme(id) {
  try { localStorage.setItem(THEME_KEY, id); } catch { /* this visit only */ }
  applyTheme(THEMES.find((t) => t.id === id) || THEMES[0]);
}
applyTheme();
// Another window or app on this device picked a theme.
addEventListener("storage", (event) => { if (event.key === THEME_KEY) applyTheme(); });
