// The reader's theme, `interface.theme` (ADR-0114): one of ui-language.md §2's palettes, or
// "system". Read as type_scale.js reads the type size, so a page view never fails on it: a missing,
// invalid or unreadable value is "system". No workerd-only imports: vitest runs this under Node.

import PALETTES from "../../../src/cyris/adapters/output/palettes.json";
import { createSettingRead } from "./type_scale.js";

export const THEMES = ["system", ...Object.keys(PALETTES)];

export const createTheme = (options) =>
  createSettingRead({ ...options, key: "interface.theme", valid: (value) => THEMES.includes(value), fallback: "system", what: "theme" });
