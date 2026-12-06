export type Theme = "light" | "dark";
export type ThemeMode = Theme | "system";
export type PresetId = "threadkeep" | "graphite" | "ocean" | "sand" | "prism";
export type ColorField = "accent" | "background" | "foreground";
export type Palette = Record<ColorField, string>;
export type FontChoice = { id: string; family: string };
export interface AppearancePreferences {
  /** 2 = 白底科技感默认档位（Prism）；1 为旧版默认（Threadkeep）。 */
  schemaVersion: 2;
  mode: ThemeMode;
  presetId: PresetId | "custom";
  custom: { basePreset: PresetId; light: Partial<Palette>; dark: Partial<Palette> } | null;
  uiFont: FontChoice;
  codeFont: FontChoice;
}
export interface AppearanceController {
  preferences: AppearancePreferences;
  theme: Theme;
  storageError: boolean;
  setMode(mode: ThemeMode): void;
  setPreset(id: PresetId | "custom"): void;
  setColor(field: ColorField, hex: string): void;
  resetColor(field: ColorField): void;
  setFont(kind: "ui" | "code", choice: FontChoice): void;
  resetAppearance(): void;
}

export const APPEARANCE_STORAGE_KEY = "threadkeep-webui.appearance";
export const APPEARANCE_APPLIED_EVENT = "threadkeep-webui.appearance-applied";
export const DEFAULT_APPEARANCE: AppearancePreferences = {
  schemaVersion: 2, mode: "light", presetId: "prism", custom: null,
  uiFont: { id: "system", family: "" }, codeFont: { id: "default", family: "" },
};

export const THEME_PRESETS: Array<{ id: PresetId; name: string; light: Palette; dark: Palette }> = [
  { id: "threadkeep", name: "Threadkeep", light: { accent: "#27272A", background: "#FAFAFA", foreground: "#202124" }, dark: { accent: "#E4E4E7", background: "#18181B", foreground: "#E4E4E7" } },
  { id: "graphite", name: "Graphite", light: { accent: "#52525B", background: "#FFFFFF", foreground: "#242426" }, dark: { accent: "#B3B3BC", background: "#18181B", foreground: "#E4E4E7" } },
  { id: "ocean", name: "Ocean", light: { accent: "#0169CC", background: "#F4F8FC", foreground: "#152A3E" }, dark: { accent: "#76B8F5", background: "#101C29", foreground: "#E1EBF5" } },
  { id: "sand", name: "Sand", light: { accent: "#976337", background: "#FAF5EB", foreground: "#3A3026" }, dark: { accent: "#D7AD79", background: "#241F19", foreground: "#EDE3D6" } },
  // 白底 + 冷蓝强调：工作区纯白，画布冷灰，靠发丝描边而非阴影分层。
  { id: "prism", name: "Prism", light: { accent: "#2563EB", background: "#F7F9FC", foreground: "#0B1220" }, dark: { accent: "#7AA2F7", background: "#0B1220", foreground: "#E6EDF7" } },
];

const UI_SYSTEM = '-apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", "Noto Sans SC", "PingFang SC", "Hiragino Sans GB", system-ui, Roboto, "Helvetica Neue", Arial, sans-serif, "Apple Color Emoji", "Segoe UI Emoji"';
const CODE_DEFAULT = '"JetBrains Mono", "SFMono-Regular", "SF Mono", "Fira Code", "Cascadia Code", "Source Code Pro", Menlo, Consolas, "Noto Sans Mono CJK SC", "Noto Sans SC", "Microsoft YaHei", monospace';
const UI_FONTS: Record<string, string> = {
  system: UI_SYSTEM,
  sans: 'Arial, "Noto Sans", "Noto Sans SC", "Microsoft YaHei", sans-serif',
  serif: 'Georgia, "Noto Serif SC", "Songti SC", "SimSun", serif',
};
const CODE_FONTS: Record<string, string> = {
  default: CODE_DEFAULT,
  consolas: `Consolas, ${CODE_DEFAULT}`,
  cascadia: `"Cascadia Code", ${CODE_DEFAULT}`,
  jetbrains: `"JetBrains Mono", ${CODE_DEFAULT}`,
};

export function normalizeHex(value: string): string | null {
  if (typeof value !== "string") return null;
  const hex = value.trim().replace(/^#/, "");
  if (/^[0-9a-f]{3}$/i.test(hex)) return `#${hex.split("").map((c) => c + c).join("").toUpperCase()}`;
  return /^[0-9a-f]{6}$/i.test(hex) ? `#${hex.toUpperCase()}` : null;
}

export function normalizeFontFamily(value: string): string | null {
  if (typeof value !== "string" || Array.from(value).some((character) => character.charCodeAt(0) < 32 || character.charCodeAt(0) === 127)) return null;
  const family = value.trim();
  return family.length > 0 && family.length <= 80 && /^[\p{L}\p{N} _.-]+$/u.test(family) ? family : null;
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}
function isPreset(value: unknown): value is PresetId {
  return THEME_PRESETS.some((preset) => preset.id === value);
}
// 品牌改名兼容：旧预设 id `zhixu` 归一为新 `threadkeep`。
function normalizePresetId(value: unknown): unknown {
  return value === "zhixu" ? "threadkeep" : value;
}
export function normalizeFontChoice(value: unknown, kind: "ui" | "code"): FontChoice {
  const source = record(value);
  const choices = kind === "ui" ? UI_FONTS : CODE_FONTS;
  if (typeof source.id === "string" && Object.hasOwn(choices, source.id)) return { id: source.id, family: "" };
  const family = typeof source.family === "string" ? normalizeFontFamily(source.family) : null;
  if (source.id === "custom" && family) return { id: "custom", family };
  return { id: kind === "ui" ? "system" : "default", family: "" };
}

export function normalizeAppearance(value: unknown): AppearancePreferences {
  const source = record(value);
  const version = source.schemaVersion;
  if (version !== 1 && version !== 2) return structuredClone(DEFAULT_APPEARANCE);
  const custom = record(source.custom);
  const normalizeOverrides = (value: unknown): Partial<Palette> => {
    const source = record(value);
    const result: Partial<Palette> = {};
    for (const field of ["accent", "background", "foreground"] as const) {
      const hex = typeof source[field] === "string" ? normalizeHex(source[field]) : null;
      if (hex) result[field] = hex;
    }
    return result;
  };
  const normalizedCustom = isPreset(normalizePresetId(custom.basePreset)) ? {
    basePreset: normalizePresetId(custom.basePreset) as PresetId, light: normalizeOverrides(custom.light), dark: normalizeOverrides(custom.dark),
  } : null;
  // v1 → v2：旧默认档位（Threadkeep，近黑强调色 + 米白底）迁移到白底科技感（Prism）。
  // 只有「仍是旧默认且没有自定义覆盖」的偏好会被改写；显式选过的主题保留。
  const storedPresetId = isPreset(normalizePresetId(source.presetId))
    ? normalizePresetId(source.presetId) as PresetId
    : source.presetId === "custom" && normalizedCustom
      ? "custom"
      : "prism";
  const migratedPresetId = version === 1 && storedPresetId === "threadkeep" && !normalizedCustom
    ? "prism"
    : storedPresetId;
  return {
    schemaVersion: 2,
    mode: source.mode === "light" || source.mode === "dark" || source.mode === "system" ? source.mode : "light",
    presetId: migratedPresetId,
    custom: normalizedCustom,
    uiFont: normalizeFontChoice(source.uiFont, "ui"),
    codeFont: normalizeFontChoice(source.codeFont, "code"),
  };
}

export function getPalette(preferences: AppearancePreferences, theme: Theme): Palette {
  const presetId = preferences.presetId === "custom" ? preferences.custom?.basePreset : preferences.presetId;
  const preset = THEME_PRESETS.find((item) => item.id === presetId) ?? THEME_PRESETS[0];
  return { ...preset[theme], ...(preferences.presetId === "custom" ? preferences.custom?.[theme] : {}) };
}

function rgb(hex: string): number[] {
  return [1, 3, 5].map((start) => parseInt(hex.slice(start, start + 2), 16));
}
function luminance(hex: string): number {
  const [r, g, b] = rgb(hex).map((value) => {
    const n = value / 255;
    return n <= 0.04045 ? n / 12.92 : ((n + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
export function contrastRatio(firstHex: string, secondHex: string): number {
  const first = normalizeHex(firstHex), second = normalizeHex(secondHex);
  if (!first || !second) return 1;
  const a = luminance(first), b = luminance(second);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}
function readableOn(background: string): string {
  return contrastRatio(background, "#FFFFFF") > contrastRatio(background, "#0D0D0D") ? "#FFFFFF" : "#0D0D0D";
}
/**
 * Keep a chosen colour recognisable but never invisible: when the user picks an
 * accent that sits too close to the surface it is tinted towards the readable
 * foreground until the text/background pair clears the WCAG body-text ratio.
 * A white accent used to paint the active rail item white-on-white; this is the
 * guard that stops that class of bug for every custom palette.
 */
function ensureReadable(color: string, background: string, min: number, fallback: string): string {
  if (contrastRatio(color, background) >= min) return color;
  for (let step = 0.12; step < 1; step += 0.08) {
    const candidate = mix(color, fallback, step);
    if (contrastRatio(candidate, background) >= min) return candidate;
  }
  return fallback;
}
function mix(first: string, second: string, amount: number): string {
  const a = rgb(first), b = rgb(second);
  return `#${a.map((n, i) => Math.round(n * (1 - amount) + b[i] * amount).toString(16).padStart(2, "0")).join("").toUpperCase()}`;
}
function hsl(hex: string): string {
  const [r, g, b] = rgb(hex).map((n) => n / 255);
  const max = Math.max(r, g, b), min = Math.min(r, g, b), delta = max - min;
  const l = (max + min) / 2;
  const s = delta === 0 ? 0 : delta / (1 - Math.abs(2 * l - 1));
  let h = 0;
  if (delta) h = max === r ? ((g - b) / delta + 6) % 6 : max === g ? (b - r) / delta + 2 : (r - g) / delta + 4;
  return `${+(h * 60).toFixed(3)} ${+(s * 100).toFixed(3)}% ${+(l * 100).toFixed(3)}%`;
}

// Match the CSS fallback palette exactly, including preset preview colours.
const THREADKEEP_LIGHT = {
  "--background": "0 0% 98.039%",
  "--foreground": "225 5.882% 13.333%",
  "--card": "0 0% 100%",
  "--popover": "0 0% 100%",
  "--primary": "240 3.704% 15.882%",
  "--primary-foreground": "0 0% 98.039%",
  "--secondary": "240 4.762% 95.882%",
  "--muted": "240 4.762% 95.882%",
  "--muted-foreground": "240 3.83% 46.078%",
  "--accent": "240 7.692% 92.353%",
  "--accent-foreground": "240 3.704% 15.882%",
  "--border": "240 5.882% 90%",
  "--input": "240 3.67% 57.255%",
  "--ring": "240 3.704% 15.882%",
  "--surface-app": "0 0% 98.039%",
  "--surface-panel": "0 0% 100%",
  "--surface-raised": "0 0% 100%",
  // 画布与导航栏保持浅灰：白色工作区靠这层灰才看得见右侧圆角。
  "--app-canvas": "240 4.762% 95.882%",
  "--sidebar": "240 5% 96%",
  "--sidebar-selected": "203 96% 94%",
  "--sidebar-accent": "240 7.692% 92.353%",
  "--nav-active-bg": "203 96% 94%",
  "--nav-active-fg": "201 96% 32%",
  "--nav-active-ring": "201 96% 42%",
  "--inline-token-highlight": "#27272A", "--temporary-control-active": "#27272A",
};
const THREADKEEP_DARK = {
  "--background": "240 5.882% 10%",
  "--foreground": "240 5.882% 90%",
  "--card": "240 4.478% 13.137%",
  "--popover": "240 4.478% 13.137%",
  "--primary": "240 5.882% 90%",
  "--primary-foreground": "240 5.882% 10%",
  "--secondary": "240 5.085% 11.569%",
  "--muted": "240 5.085% 11.569%",
  "--muted-foreground": "240 5.028% 64.902%",
  "--accent": "240 5.618% 17.451%",
  "--accent-foreground": "240 5.882% 90%",
  "--border": "240 3.704% 21.176%",
  "--input": "240 3.766% 46.863%",
  "--ring": "240 5.882% 90%",
  "--surface-app": "240 5.882% 10%",
  "--surface-panel": "240 4.478% 13.137%",
  "--surface-raised": "240 4.478% 13.137%",
  "--app-canvas": "240 5.882% 8%",
  "--sidebar": "240 5.085% 11.569%",
  "--sidebar-selected": "205 45% 18%",
  "--sidebar-accent": "240 5.618% 17.451%",
  "--nav-active-bg": "205 45% 18%",
  "--nav-active-fg": "199 89% 74%",
  "--nav-active-ring": "199 89% 50%",
  "--inline-token-highlight": "#E4E4E7", "--temporary-control-active": "#E4E4E7",
};

// 白底科技感（Prism）：工作区纯白 + 冷灰画布 + 电光蓝强调。
// 层级靠发丝描边与留白，不靠重阴影；这是 StyleKit sidebar-fixed 令牌的白底变体。
const PRISM_LIGHT = {
  "--background": "216 45% 98%",
  "--foreground": "220 49% 8%",
  "--card": "0 0% 100%",
  "--popover": "0 0% 100%",
  "--primary": "221 83% 53%",
  "--primary-foreground": "0 0% 100%",
  "--secondary": "210 40% 96%",
  "--muted": "210 40% 96%",
  "--muted-foreground": "215 16% 47%",
  "--accent": "214 95% 93%",
  "--accent-foreground": "224 76% 48%",
  "--border": "214 32% 91%",
  "--input": "215 20% 65%",
  "--ring": "221 83% 53%",
  "--surface-app": "216 45% 98%",
  "--surface-panel": "0 0% 100%",
  "--surface-raised": "0 0% 100%",
  "--app-canvas": "210 40% 96%",
  "--sidebar": "210 40% 96%",
  "--sidebar-selected": "214 95% 93%",
  "--sidebar-accent": "214 95% 93%",
  "--nav-active-bg": "214 95% 93%",
  "--nav-active-fg": "224 76% 48%",
  "--nav-active-ring": "221 83% 53%",
  "--inline-token-highlight": "#2563EB", "--temporary-control-active": "#2563EB",
};
const PRISM_DARK = {
  "--background": "220 49% 8%",
  "--foreground": "215 50% 93%",
  "--card": "220 40% 12%",
  "--popover": "220 40% 12%",
  "--primary": "217 91% 76%",
  "--primary-foreground": "220 49% 8%",
  "--secondary": "220 33% 16%",
  "--muted": "220 33% 16%",
  "--muted-foreground": "215 20% 65%",
  "--accent": "220 40% 18%",
  "--accent-foreground": "217 91% 76%",
  "--border": "220 26% 21%",
  "--input": "215 20% 45%",
  "--ring": "217 91% 76%",
  "--surface-app": "220 49% 8%",
  "--surface-panel": "220 40% 12%",
  "--surface-raised": "220 40% 12%",
  "--app-canvas": "220 45% 6%",
  "--sidebar": "220 45% 10%",
  "--sidebar-selected": "220 40% 18%",
  "--sidebar-accent": "220 40% 18%",
  "--nav-active-bg": "220 40% 18%",
  "--nav-active-fg": "217 91% 76%",
  "--nav-active-ring": "217 91% 60%",
  "--inline-token-highlight": "#7AA2F7", "--temporary-control-active": "#7AA2F7",
};
export function resolveAppearance(preferences: AppearancePreferences, theme: Theme): Record<string, string> {
  const palette = getPalette(preferences, theme);
  const { accent, background, foreground } = palette;
  const safeForeground = readableOn(background);
  const surface = mix(background, safeForeground, theme === "dark" ? 0.035 : 0.025);
  const secondary = mix(background, safeForeground, 0.06);
  const accentSurface = mix(background, accent, theme === "dark" ? 0.22 : 0.15);
  // A near-white accent must still paint visible controls: 3:1 against the page
  // is the floor for a filled button or an icon stroke.
  const primary = ensureReadable(accent, background, 3, safeForeground);
  // Selected states (rail pill, popover rows) are text on a tinted surface: the
  // ink must stay readable even when the accent itself is white.
  const accentInk = ensureReadable(accent, accentSurface, 4.5, safeForeground);
  const navSurface = mix(background, accentInk, theme === "dark" ? 0.2 : 0.11);
  const navInk = ensureReadable(accentInk, navSurface, 4.5, safeForeground);
  const tokens: Record<string, string> = {
    "--background": hsl(background), "--foreground": hsl(foreground), "--card": hsl(surface), "--popover": hsl(surface),
    "--primary": hsl(primary), "--primary-foreground": hsl(readableOn(primary)), "--secondary": hsl(secondary), "--muted": hsl(secondary),
    "--muted-foreground": hsl(mix(background, foreground, 0.68)), "--accent": hsl(accentSurface),
    "--accent-foreground": hsl(accentInk), "--border": hsl(mix(background, safeForeground, 0.18)),
    "--surface-app": hsl(secondary), "--surface-panel": hsl(surface),
    // 图标栏保留一层极浅的底色（参考 ChatGPT 桌面端的三层色阶）。
    "--sidebar": hsl(mix(background, safeForeground, 0.045)),
    "--app-canvas": hsl(mix(background, safeForeground, 0.045)),
    // Right-hand rails stay pure white in light mode, whatever the palette.
    "--surface-raised": theme === "dark" ? hsl(surface) : "0 0% 100%",
    "--sidebar-accent": hsl(mix(background, accent, 0.1)), "--inline-token-highlight": accent, "--temporary-control-active": accent,
    "--nav-active-bg": hsl(navSurface), "--nav-active-fg": hsl(navInk),
    "--nav-active-ring": hsl(mix(navSurface, navInk, 0.32)),
    "--sidebar-selected": hsl(navSurface),
  };
  const hasOverrides = preferences.presetId === "custom" && Object.keys(preferences.custom?.[theme] ?? {}).length > 0;
  const base = preferences.presetId === "custom" ? preferences.custom?.basePreset : preferences.presetId;
  if (!hasOverrides) {
    if (base === "threadkeep") Object.assign(tokens, theme === "dark" ? THREADKEEP_DARK : THREADKEEP_LIGHT);
    else if (base === "prism") Object.assign(tokens, theme === "dark" ? PRISM_DARK : PRISM_LIGHT);
  }
  const aliases = {
    "--card-foreground": "--foreground", "--popover-foreground": "--foreground", "--secondary-foreground": "--foreground",
    "--border-soft": "--border",
    "--temporary-accent": "--accent-foreground", "--temporary-foreground": "--accent-foreground", "--temporary-border": "--accent-foreground",
    "--sidebar-foreground": "--foreground", "--sidebar-accent-foreground": "--foreground",
    "--sidebar-border": "--border", "--settings-canvas": "--background", "--settings-surface": "--surface-panel",
  };
  for (const [key, source] of Object.entries(aliases)) tokens[key] = tokens[source];
  // 页面画布统一白底（暗色仍跟随背景色）；保留该键是因为启动脚本按固定键集校验快照。
  if (theme !== "dark") tokens["--settings-canvas"] = "0 0% 100%";
  // Input boundaries need stronger contrast than decorative dividers, including
  // when a custom palette places the card close to the canvas colour.
  tokens["--input"] ??= hsl(ensureReadable(
    ensureReadable(mix(background, safeForeground, 0.18), surface, 3, safeForeground),
    background, 3, safeForeground,
  ));
  tokens["--ring"] ??= tokens["--accent-foreground"];
  const ui = preferences.uiFont;
  const code = preferences.codeFont;
  tokens["--font-ui"] = ui.id === "custom" ? `"${normalizeFontFamily(ui.family) ?? "sans-serif"}", ${UI_SYSTEM}` : UI_FONTS[ui.id] ?? UI_SYSTEM;
  tokens["--font-code"] = code.id === "custom" ? `"${normalizeFontFamily(code.family) ?? "monospace"}", ${CODE_DEFAULT}` : CODE_FONTS[code.id] ?? CODE_DEFAULT;
  tokens["--font-display"] = tokens["--font-ui"];
  tokens["--appearance-safe-foreground"] = safeForeground;
  return tokens;
}

// A stable non-cryptographic signature detects stale cache/config pairs; values remain untrusted.
export function appearanceSignature(preferences: AppearancePreferences): string {
  const value = JSON.stringify(preferences);
  let hash = 2166136261;
  for (let i = 0; i < value.length; i++) hash = Math.imul(hash ^ value.charCodeAt(i), 16777619);
  return (hash >>> 0).toString(16);
}

export function serializeAppearance(preferences: AppearancePreferences): string {
  const canonical = normalizeAppearance(preferences);
  return JSON.stringify({ ...canonical, snapshot: {
    version: 1, signature: appearanceSignature(canonical),
    light: resolveAppearance(canonical, "light"), dark: resolveAppearance(canonical, "dark"),
  } });
}
