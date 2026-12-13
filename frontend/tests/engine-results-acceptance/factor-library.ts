/** Called only by the genuine completed-run browser harness; no route mocking. */
import { expect, type Page, type Response } from "@playwright/test";

export async function assertFactorLibraryNavigation(
  page: Page,
  ids: {
    factorId: string;
    versionId: string;
    runId: string;
    snapshotId: string;
    analysisId: string;
  },
) {
  const prefix = process.env.E2E_APP_SUBPATH || "";
  const library = `${prefix}/factors/${ids.factorId}/versions/${ids.versionId}`;
  const origin = new URL(page.url()).origin;
  const releaseNotice = page.getByRole("heading", {
    name: "Explicit historical result release required",
    exact: true,
  });
  const paths = [
    library,
    `${prefix}/api/v1/factors/capabilities`,
    `${prefix}/api/v1/factors/${ids.factorId}/versions/${ids.versionId}`,
  ];
  // Fixed-position HTTP statuses only. Never capture response bodies, URLs,
  // credentials, tenant IDs or DOM content in the shared diagnostics.
  const statuses = [0, 0, 0];
  const observe = (response: Response) => {
    const url = new URL(response.url());
    if (url.origin !== origin) return;
    const index = paths.indexOf(url.pathname);
    if (index !== -1) statuses[index] = response.status();
  };
  page.on("response", observe);
  try {
    await page.goto(library);
    await expect(
      page.getByRole("heading", {
        name: "Research execution snapshots",
        exact: true,
      }),
    ).toBeVisible();
  } catch (error) {
    console.log("FACTOR_LIBRARY_NAV_V1:" + statuses.join(","));
    throw error;
  } finally {
    page.off("response", observe);
  }
  await expect(
    page.getByText(
      "Direct analysis result recorded; measurement is not released here.",
      { exact: true },
    ),
  ).toBeVisible();
  await page
    .getByRole("link", {
      name: `Open execution snapshot ${ids.snapshotId}`,
      exact: true,
    })
    .click();
  await expect(page).toHaveURL(
    new RegExp(
      `/engine-runs/${ids.runId}/snapshots/${ids.snapshotId}(?:\\?.*)?$`,
    ),
  );
  // The URL changes before the protected read releases its storage guard.
  await expect(releaseNotice).toBeVisible();
  await page.reload();
  await expect(
    page.getByRole("button", { name: /release/i }).first(),
  ).toBeVisible();
  await page.goBack();
  await expect(
    page.getByRole("heading", {
      name: "Research execution snapshots",
      exact: true,
    }),
  ).toBeVisible();
  await page
    .getByRole("link", { name: "Open declared direct analysis", exact: true })
    .click();
  await expect(page).toHaveURL(
    new RegExp(
      `/engine-runs/${ids.runId}/analyses/${ids.analysisId}(?:\\?.*)?$`,
    ),
  );
  await expect(releaseNotice).toBeVisible();
  await page.goBack();
  await expect(
    page.getByRole("heading", {
      name: "Research execution snapshots",
      exact: true,
    }),
  ).toBeVisible();
  // No release button was clicked and no legacy snapshot route was used.
}
