const pickerTitle = /^(select files to download|выберите файлы для (скачивания|загрузки))$/i;
const audioLabel = /^(audio only|только аудио|только звук)/i;

/** New Zoom opens a picker; old Zoom starts the downloads immediately. */
export async function selectAudioOnly(page, log) {
  const heading = page.getByRole('heading', { name: pickerTitle });
  try {
    await heading.waitFor({ state: 'visible', timeout: 8000 });
  } catch {
    log.info('AUDIO_PICKER: absent, keeping legacy direct download flow');
    return false;
  }

  const tree = page.locator('[role="tree"], [role="treegrid"]')
    .filter({ hasText: /audio only|только аудио|только звук/i }).first();
  const audioRow = tree.getByRole('treeitem', { name: audioLabel });
  await audioRow.waitFor({ state: 'visible', timeout: 10000 });
  const audio = audioRow.getByRole('checkbox');
  if (await audio.count() !== 1) throw new Error('AUDIO_PICKER_AUDIO_NOT_UNIQUE');

  // Do not rely on Zoom's defaults: clear video, transcript and parent selection.
  const checkboxes = tree.getByRole('checkbox');
  for (let i = 0; i < await checkboxes.count(); i++) {
    const checkbox = checkboxes.nth(i);
    // Zoom renders a decorative knob on top of the native input.
    if (await checkbox.isChecked()) await checkbox.uncheck({ timeout: 5000, force: true });
  }
  await audio.check({ timeout: 5000, force: true });
  let checked = 0;
  for (let i = 0; i < await checkboxes.count(); i++) {
    if (await checkboxes.nth(i).isChecked()) checked++;
  }
  if (!await audio.isChecked() || checked !== 1) {
    throw new Error('AUDIO_PICKER_NOT_AUDIO_ONLY');
  }
  const download = page.getByRole('button', {
    name: /^(download|скачать|загрузить)\s*(\(\s*1\s*\))?$/i,
  });
  if (await download.count() !== 1 || !await download.isEnabled()) {
    throw new Error('AUDIO_PICKER_DOWNLOAD_NOT_READY');
  }
  log.info('AUDIO_PICKER: only audio selected; clicking Download (1)');
  await download.click({ timeout: 10000 });
  return true;
}

// Zoom renamed the player menu to "More actions". Don't click the separate
// "Download Recording 1" control, which can start video instead of audio.
const moreLabel = /^(?:more(?: actions| options)?|ещ[её](?: действия)?|дополнительные действия|другие действия)$/i;
export async function findRecordingDownload(page, findBulk) {
  const direct = await findBulk();
  if (direct) return direct;
  const more = page.getByRole('button', {name: moreLabel});
  await more.waitFor({state: 'visible', timeout: 5000}).catch(() => {});
  if (!await more.isVisible().catch(() => false)) return null;
  try {
    await more.click({timeout: 5000});
  } catch (error) {
    if (error.name !== 'TimeoutError') throw error;
    // Zoom can expose the popup on hover and cover the More button before
    // Playwright finishes clicking. Reuse it instead of toggling it closed.
    const openItem = await findBulk();
    if (openItem) {
      console.info('DOWNLOAD_MENU: already open after pointer timeout');
      return openItem;
    }
    if (!await more.isVisible().catch(() => false)) return null;
    console.info('DOWNLOAD_MENU: opening with keyboard after pointer timeout');
    await more.press('Enter', {timeout: 3000});
  }
  // The menu is rendered asynchronously, sometimes after an animation.
  for (let attempt = 0; attempt < 10; attempt++) {
    const button = await findBulk();
    if (button) return button;
    await page.waitForTimeout(250);
  }
  return null;
}

// Only retry initial navigation, before any passcode submission or download.
export async function initialRecordingState(page, detect, scriptFailed, retry) {
  let state = await detect(page);
  let retried = false;
  for (let poll = 0; state.state === 'unknown' && poll < 30; poll++) {
    await page.waitForTimeout(1000);
    if (poll >= 2 && scriptFailed() && !retried) {
      retried = true;
      await retry();
    }
    state = await detect(page);
  }
  return state;
}
