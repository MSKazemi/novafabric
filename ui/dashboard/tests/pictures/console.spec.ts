/**
 * Picture tests: the console shell and five main views at four widths in both themes, on fixed
 * data. A difference of one pixel fails. See playwright.pictures.config.ts.
 */
import { copyFile } from 'node:fs/promises';
import { test, expect } from '@playwright/test';
import { MAIN_VIEWS, openMainView, THEMES, WIDTHS } from '../e2e/fixtures/main-views';

for (const view of MAIN_VIEWS) {
  for (const width of WIDTHS) {
    for (const theme of THEMES) {
      const name = `${view.name}-${width}-${theme}.png`;
      test(name, async ({ page }, info) => {
        await openMainView(page, view, width, theme);
        await expect.soft(page).toHaveScreenshot(name);
        // Also with the results, so that an update made on another machine can be copied back.
        await copyFile(info.snapshotPath(name), info.outputPath(name));
      });
    }
  }
}
