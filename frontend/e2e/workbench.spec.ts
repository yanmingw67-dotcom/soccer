import { expect, test } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import type { Report } from '../src/model';

function auditPath(file: string) {
  return join(process.env.FRA_P3_EVIDENCE_DIR!, file);
}

test('TEST workbench, single and batch jobs, retry, frozen data, references and models', async ({ page }) => {
  const token = process.env.FRA_P3_E2E_TOKEN!;
  const auth = { Authorization: `Bearer ${token}`, Origin: 'http://127.0.0.1:4173' };
  const fixture = JSON.parse(readFileSync(auditPath('browser-fixture.json'), 'utf8'));
  await page.goto('/');
  await expect(page.getByRole('heading', { name: '登录工作台' })).toBeVisible();
  expect((await page.request.get('/api/v1/coverage')).status()).toBe(401);
  await page.getByLabel('工作台访问令牌').fill(token);
  await page.getByRole('button', { name: '登录' }).click();
  await expect(page.getByText('竞彩足球来源不可用')).toBeVisible();
  await page.screenshot({ path: auditPath('workbench-home.png') });

  await page.getByLabel('业务日期').fill(fixture.day);
  await page.getByRole('button', { name: '普通研究赛事' }).click();
  const [home, away] = fixture.targets.map((id: string) => page.locator(`[data-match-id="${id}"]`));
  const first = home;
  await expect(first).toBeVisible();
  await first.getByRole('button', { name: '研究', exact: true }).click();
  const waitForReport = page.getByRole('button', { name: '查看冻结报告' });
  await expect(waitForReport).toBeVisible({ timeout: 35000 });
  const response = page.waitForResponse(res => res.url().includes('/api/v1/research/runs/'));
  await waitForReport.click();
  const frozen = await (await response).json() as Report;
  expect(frozen.namespace).toBe('TEST');
  expect(frozen.body.status).toBe('COMPLETE');
  await expect(page.getByText('同一球员的缺阵信息与首发信息存在冲突。').first()).toBeVisible();
  await page.getByRole('button', { name: '查看反证' }).first().click();
  await expect(page.getByText(/预计首发/).first()).toBeVisible();
  await page.getByRole('button', { name: '关闭证据' }).click();
  const heat = page.getByRole('table', { name: '比分概率热图' });
  for (const family of ['B1', 'B0', 'B2'] as const) {
    await page.getByRole('button', { name: family, exact: true }).click();
    const expected = frozen.body.predictions[family].distribution;
    await expect(heat.locator('td').first()).toHaveAttribute('data-probability', String(expected.grid[0][0]));
    await expect(page.getByText(`${(expected.derived.wdl_home_draw_away[0] * 100).toFixed(2)}%`, { exact: true }).first()).toBeVisible();
    await expect(page.getByText('完整概率网格外的尾部', { exact: false })).toBeVisible();
    expect(expected.grid.flat().reduce((a, b) => a + b, expected.tail_mass)).toBeCloseTo(1, 9);
    expect(expected.derived.top_scores[0][2]).toBe(expected.grid[expected.derived.top_scores[0][0]][expected.derived.top_scores[0][1]]);
  }
  await page.getByRole('button', { name: '查看证据' }).first().click();
  await expect(page.getByRole('heading', { name: '证据详情' })).toBeVisible();
  await page.getByRole('button', { name: '关闭证据' }).click();
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: auditPath('workbench-report.png'), fullPage: true });

  await page.getByRole('button', { name: '每日赛事' }).click();
  await home.getByLabel('选择 Alpha 对 Beta').check();
  await away.getByLabel('选择 Gamma 对 Delta').check();
  await page.getByRole('button', { name: '批量研究（2）' }).click();
  await expect(page.getByRole('button', { name: '查看冻结报告' })).toHaveCount(2, { timeout: 35000 });
  await page.getByRole('button', { name: '预测档案' }).click();
  await expect(page.getByRole('button', { name: /Gamma · Delta/ })).toBeVisible();

  const blocked = await page.request.post('/api/v1/jobs', {
    headers: auth, data: { idempotency_key: 'e2e-source', kind: 'SOURCE_REFRESH' },
  });
  expect(blocked.status()).toBe(202);
  const { id } = await blocked.json();
  await expect.poll(async () => {
    const res = await page.request.get(`/api/v1/jobs/${id}`, { headers: auth });
    return (await res.json()).state;
  }).toBe('BLOCKED');
  await page.getByRole('button', { name: '任务管理' }).click();
  await page.getByRole('button', { name: /刷新数据源/ }).click();
  await page.getByRole('button', { name: '重试' }).click();
  await expect.poll(async () => {
    const res = await page.request.get(`/api/v1/jobs/${id}`, { headers: auth });
    return (await res.json()).items[0].attempt;
  }).toBe(2);
  await page.getByRole('button', { name: '数据源与覆盖' }).click();
  await expect(page.getByText('来源连接')).toBeVisible();
});
