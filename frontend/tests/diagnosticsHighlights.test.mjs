import assert from 'node:assert/strict';
import test from 'node:test';

import { highlightSource } from '../src/features/diagnostics/discoveryState.ts';
import {
  highlightDetail,
  highlightPanels,
  selectedHighlight,
} from '../src/features/diagnostics/highlightsState.ts';

const RUN = {
  tool: 'e3sm_diags',
  url: 'https://web.lcrc.anl.gov/public/e3sm/x/case/e3sm_diags/atm_monthly_180x360_aave/model_vs_obs_1985-2014/viewer/',
  subsection: 'atm_monthly_180x360_aave',
  comparison: 'model_vs_obs',
  startYear: 1985,
  endYear: 2014,
  tsStartYear: null,
  tsEndYear: null,
};

const plot = (overrides = {}) => ({
  key: 'lat_lon/GPCP_v3.2/PRECT-ANN-global',
  title: 'Precipitation',
  path: 'lat_lon/GPCP_v3.2/GPCP_v3.2-PRECT-ANN-global.png',
  variable: 'PRECT',
  reference: 'GPCP_v3.2',
  season: 'ANN',
  region: 'global',
  composite: true,
  ...overrides,
});

const SUMMARY = plot({
  key: 'cmip6/amip',
  title: 'CMIP6 AMIP comparison',
  path: 'viewer/cmip6-comparison-data/cmip6_amip.png',
  variable: null,
  reference: 'CMIP6 amip',
  season: null,
  region: null,
  composite: false,
});

const PANELS = {
  diff: { width: 1050, height: 495, top: 1055, left: 165 },
  test: { width: 1050, height: 505, top: 60, left: 165 },
  ref: { width: 1050, height: 505, top: 555, left: 165 },
};

test('the first plot leads until another offered plot is chosen', () => {
  const plots = [plot(), SUMMARY];
  assert.equal(selectedHighlight(plots, null), plots[0]);
  assert.equal(selectedHighlight(plots, 'cmip6/amip'), SUMMARY);
  assert.equal(selectedHighlight(plots, 'lat_lon/gone'), plots[0]);
  assert.equal(selectedHighlight([], 'cmip6/amip'), null);
});

test('the source names the kind of run, its years, and its identifier', () => {
  assert.equal(
    highlightSource(RUN),
    'E3SM Diags · model vs observations · 1985–2014 · atm_monthly_180x360_aave',
  );
  assert.equal(
    highlightSource({ ...RUN, comparison: 'model_vs_model', startYear: null, endYear: null }),
    'E3SM Diags · model vs model · atm_monthly_180x360_aave',
  );
});

test('a plot is described in the archive terms it has', () => {
  assert.equal(highlightDetail(plot()), 'PRECT · ANN · global');
  assert.equal(highlightDetail(SUMMARY), '');
});

test('a composite is cut into model, reference, and difference, in that order', () => {
  const panels = highlightPanels(plot(), { panels: PANELS, imageWidth: 1275 });
  assert.deepEqual(
    panels.map(({ view, label }) => [view, label]),
    [
      ['test', 'Model'],
      ['ref', 'Reference · GPCP_v3.2'],
      ['diff', 'Model − reference'],
    ],
  );
  assert.equal(panels[2].panel, PANELS.diff);
  assert.equal(
    highlightPanels(plot({ reference: null }), { panels: PANELS, imageWidth: 1275 })[1].label,
    'Reference',
  );
});

test('summary figures and uncroppable layouts are shown whole', () => {
  assert.deepEqual(highlightPanels(SUMMARY, { panels: PANELS, imageWidth: 1275 }), []);
  assert.deepEqual(highlightPanels(plot(), { panels: PANELS, imageWidth: null }), []);
  assert.deepEqual(highlightPanels(plot(), { panels: {}, imageWidth: 1275 }), []);
});
