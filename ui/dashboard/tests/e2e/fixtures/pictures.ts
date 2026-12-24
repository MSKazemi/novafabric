/** Pictures of the support handoff, kept with the test's results (`test-results/`, or `--output <dir>`). */
import type { Page, TestInfo } from '@playwright/test';
import { credentialIn } from '../../live/audit-report';

/**
 * Keep `<name>.png` (the page) and `<name>-help.png` (the whole troubleshooting panel, also when
 * the view it is in scrolls). `secret` is the token of a real server: the test fails, and no
 * picture is taken, when the page shows it. A password field shows no text and is not read.
 */
export async function keepPictures(page: Page, info: TestInfo, name: string, secret = ''): Promise<void> {
  const shown = await page.evaluate(() => [
    document.body.innerText,
    ...Array.from(document.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>('input, textarea'))
      .filter((el) => el.type !== 'password').map((el) => el.value),
  ].join('\n'));
  const credential = credentialIn(shown, secret);
  if (credential) throw new Error(`no picture of ${name}: the page shows ${credential}`);
  const help = page.getByRole('region', { name: 'Local troubleshooting' });
  await page.screenshot({ path: info.outputPath(`${name}.png`), fullPage: true, animations: 'disabled' });
  await help.screenshot({ path: info.outputPath(`${name}-help.png`), animations: 'disabled' });
}
