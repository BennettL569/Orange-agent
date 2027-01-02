/**
 * Every endpoint the client calls exists in the server's OpenAPI schema (openapi.json, re-exported
 * by the server). The compile-time half (request bodies vs generated models) is src/contract.ts.
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { createClient, SUPPORTED_API_VERSION, type FetchLike, type OrangeClient } from '../src/client';

const here = path.dirname(fileURLToPath(import.meta.url));
const spec = JSON.parse(fs.readFileSync(path.join(here, '../openapi.json'), 'utf8')) as {
  info: { summary: string };
  paths: Record<string, Record<string, unknown>>;
};

/**
 * Agreed endpoints the exported schema may not list yet (when the server side is implemented in
 * parallel), as `METHOD /api/path`. Keep this empty once openapi.json is re-exported.
 */
const PENDING = new Set<string>([]);

function templateMatches(template: string, url: string): boolean {
  const re = new RegExp(`^${template.replace(/[.*+?^$()|[\]\\]/g, '\\$&').replace(/\{[^}]+\}/g, '[^/]+')}$`);
  return re.test(url);
}

function findOperation(method: string, url: string): string | null {
  const pathname = url.split('?')[0]!;
  // Literal paths first (`/points:verify` must not be read as `/points/{pid}`).
  const templates = Object.keys(spec.paths).sort((a, b) => (a.match(/\{/g)?.length ?? 0) - (b.match(/\{/g)?.length ?? 0));
  for (const template of templates) {
    if (templateMatches(template, pathname) && spec.paths[template]![method.toLowerCase()]) return `${method} ${template}`;
  }
  return null;
}

/** One call per client method (arguments are placeholders). */
const CALLS: Record<string, (c: OrangeClient) => Promise<unknown>> = {
  version: (c) => c.version(),
  createSession: (c) => c.createSession('code'),
  deleteSession: (c) => c.deleteSession(),
  getAppConfig: (c) => c.getAppConfig(),
  patchAppConfig: (c) => c.patchAppConfig({ locale: { ui_locale: 'zh-CN' } }),
  getUpdates: (c) => c.getUpdates(),
  checkUpdates: (c) => c.checkUpdates(),
  listWorkspaces: (c) => c.listWorkspaces(),
  openWorkspace: (c) => c.openWorkspace({ path: '/x', init: false }),
  removeWorkspace: (c) => c.removeWorkspace('w1'),
  listOrphanedJobs: (c) => c.listOrphanedJobs(),
  decideOrphanedJob: (c) => c.decideOrphanedJob('w1', 'J0001', 'abandon'),
  getWorkspace: (c) => c.getWorkspace('w1'),
  getConfig: (c) => c.getConfig('w1'),
  patchConfig: (c) => c.patchConfig('w1', { venues: { targets: [{ id: 'ccf-a', priority: 'primary' }] } }),
  getCache: (c) => c.getCache('w1'),
  moveCache: (c) => c.moveCache('w1', 'home'),
  listHistory: (c) => c.listHistory('w1', { limit: 50, skip: 0 }),
  previewRollback: (c) => c.previewRollback('w1', 'a1b2c3d4'),
  rollback: (c) => c.rollback('w1', 'a1b2c3d4'),
  getDirection: (c) => c.getDirection('w1'),
  putDirection: (c) => c.putDirection('w1', { text: 't', revision: 0 }),
  scanDirection: (c) => c.scanDirection('w1'),
  selectSubdirections: (c) => c.selectSubdirections('w1', { selected: ['1'], revision: 1 }),
  listPoints: (c) => c.listPoints('w1'),
  getPoint: (c) => c.getPoint('w1', 'P0001'),
  addPoint: (c) => c.addPoint('w1', { idea: 'x' }),
  uploadPointPdf: (c) => c.uploadPointPdf('w1', { name: 'a.pdf', content_base64: 'JVBERi0=' }),
  editPoint: (c) => c.editPoint('w1', 'P0001', 1, { title: 'T' }),
  syncPoint: (c) => c.syncPoint('w1', 'P0001'),
  confirmPoint: (c) => c.confirmPoint('w1', 'P0001', { revision: 1 }),
  importPoints: (c) => c.importPoints('w1', { text: '- idea' }),
  pointAction: (c) => c.pointAction('w1', 'P0001', 'verify', { revision: 1 }),
  getJudgement: (c) => c.getJudgement('w1'),
  withholdNotes: (c) => c.withholdNotes('w1', ['P0001'], true),
  claimJudgement: (c) => c.claimJudgement('w1', true),
  getNextRating: (c) => c.getNextRating('w1'),
  markScoresSeen: (c) => c.markScoresSeen('w1', ['P0001']),
  skipRating: (c) => c.skipRating('w1', { pid: 'P0001' }),
  ratePoint: (c) => c.ratePoint('w1', 'P0001', { answer: 'worth', digest: 'd', seen_before: false }),
  batchVerify: (c) => c.batchVerify('w1', ['P0001'], 'deep'),
  reviewScore: (c) => c.reviewScore('w1', 'P0001', 'N', { revision: 1, note: 'checked the closest work' }),
  markFix: (c) => c.markFix('w1', 'P0001', 'D1', { done: true, revision: 1 }),
  previewEvidence: (c) => c.previewEvidence('w1', 'P0001', { metric: 'acc', better: 'higher', method: ['R0001'], baseline: ['R0002'] }),
  getPlan: (c) => c.getPlan('w1', 'P0001'),
  savePlan: (c) => c.savePlan('w1', 'P0001', { plan: null, draft_seq: 0 }),
  lockPlan: (c) => c.lockPlan('w1', 'P0001', { draft_seq: 1, plan_seq: 0 }),
  matchPlan: (c) => c.matchPlan('w1', 'P0001', { runs: { R0001: null }, plan_seq: 1 }),
  judgePlan: (c) => c.judgePlan('w1', 'P0001', { verdict: null }),
  getPlanSheet: (c) => c.getPlanSheet('w1', 'P0001', { locale: 'en' }),
  recordEvidence: (c) => c.recordEvidence('w1', 'P0001', { metric: 'acc', better: 'higher', method: ['R0001'], baseline: ['R0002'], revision: 1 }),
  assessPlan: (c) => c.assessPlan('w1', ['P0001'], ['venue/jcp']),
  assessPoints: (c) => c.assessPoints('w1', { ids: ['P0001'] }),
  rescorePlan: (c) => c.rescorePlan('w1', ['P0001']),
  rescorePoints: (c) => c.rescorePoints('w1', { ids: ['P0001'] }),
  listQuestions: (c) => c.listQuestions('w1'),
  answerQuestion: (c) => c.answerQuestion('w1', 'Q0001', { answer: 'a' }),
  listJobs: (c) => c.listJobs('w1'),
  startJob: (c) => c.startJob('w1', { kind: 'scan', params: {} }),
  getJob: (c) => c.getJob('w1', 'J0001'),
  controlJob: (c) => c.controlJob('w1', 'J0001', 'resume'),
  getJobReport: (c) => c.getJobReport('w1', 'J0001'),
  getVenues: (c) => c.getVenues('w1', 'en'),
  listRankLists: (c) => c.listRankLists('en'),
  importRankList: (c) => c.importRankList({ content_base64: 'bmFtZQo=', filename: 'list.csv', edition: 'JCR 2025', workspace: 'w1' }, 'en'),
  importCcfFile: (c) => c.importCcfFile('JVBERi0=', 'w1', 'en'),
  removeRankList: (c) => c.removeRankList('jcr-jcr-2025', 'en'),
  lookupRanks: (c) => c.lookupRanks('0021-9991', ['jcr', 'ccf'], 'en'),
  downloadRankList: (c) => c.downloadRankList('ccf', 'w1', 'en'),
  getVenueFacts: (c) => c.getVenueFacts('Journal of Computational Physics', 'w1', 'en'),
  getVenueProfile: (c) => c.getVenueProfile('venue/mine', { workspace: 'w1', layer: 'user' }),
  saveVenueProfile: (c) => c.saveVenueProfile('venue/mine', { layer: 'user', profile: { id: 'venue/mine' } }),
  deleteVenueProfile: (c) => c.deleteVenueProfile('venue/mine', { layer: 'user', force: true }),
  exportVenueProfile: (c) => c.exportVenueProfile('tier/mine'),
  draftVenueProfile: (c) => c.draftVenueProfile({ from: 'blank', name: 'Mine' }),
  importVenueProfile: (c) => c.importVenueProfile({ yaml: 'id: venue/mine', layer: 'user' }),
  getProfileFile: (c) => c.getProfileFile('user', 'venue-mine.yaml'),
  saveProfileFile: (c) => c.saveProfileFile('user', 'venue-mine.yaml', { yaml: 'id: venue/mine' }),
  deleteProfileFile: (c) => c.deleteProfileFile('user', 'venue-mine.yaml'),
  getBudget: (c) => c.getBudget('w1'),
  getBudgetReport: (c) => c.getBudgetReport('w1', { job: 'J0001', since: '2026-11-01' }),
  raiseBudget: (c) => c.raiseBudget('w1', { amount: 10, currency: 'CNY', scope: 'job', scope_id: 'J0001' }),
  exportPack: (c) => c.exportPack('w1', { points: ['P0001'], zip: true }),
  listModels: (c) => c.listModels(),
  getRouting: (c) => c.getRouting('w1'),
  putRouting: (c) => c.putRouting({ scope: 'app', roles: {} }),
  listProviders: (c) => c.listProviders(),
  addProvider: (c) => c.addProvider({ id: 'p', kind: 'local' }),
  setProviderKey: (c) => c.setProviderKey('p', { api_key: 'k' }),
  editProvider: (c) => c.editProvider('p', { price_multiplier: 0.5, model_prices: null }),
  removeProvider: (c) => c.removeProvider('p'),
  getProviderUsage: (c) => c.getProviderUsage('p', 'w1'),
  getProviderModels: (c) => c.getProviderModels('p', true),
  testProvider: (c) => c.testProvider('p', { model: 'foo' }),
  listApis: (c) => c.listApis(),
  saveApi: (c) => c.saveApi({ id: 'openalex', kind: 'openalex' }),
  testApi: (c) => c.testApi('openalex'),
  setProviderSelfHosted: (c) => c.setProviderSelfHosted('p', true),
  setProviderZeroDataRetention: (c) => c.setProviderZeroDataRetention('p', true),
  getDataFlow: (c) => c.getDataFlow('w1'),
  listCrashReports: (c) => c.listCrashReports(),
  getCrashReport: (c) => c.getCrashReport('abc'),
  clearCrashReports: (c) => c.clearCrashReports(),
  getPermissions: (c) => c.getPermissions('w1'),
  listComputeBackends: (c) => c.listComputeBackends('w1'),
  saveComputeBackend: (c) => c.saveComputeBackend('gpu', { host: 'gpu-box', replace: false }),
  removeComputeBackend: (c) => c.removeComputeBackend('gpu'),
  testComputeBackend: (c) => c.testComputeBackend('gpu'),
  listChatAttachments: (c) => c.listChatAttachments('w1', 'thread-1'),
  attachChatFile: (c) => c.attachChatFile('w1', 'thread-1', { name: 'notes.md', content_base64: 'IyBO', overwrite: true }),
  removeChatAttachment: (c) => c.removeChatAttachment('w1', 'thread-1', 'notes.md'),
  dropChatAttachments: (c) => c.dropChatAttachments('w1', 'thread-1'),
  listConversations: (c) => c.listConversations('w1', 50),
  getConversation: (c) => c.getConversation('w1', 'thread-1'),
  renameConversation: (c) => c.renameConversation('w1', 'thread-1', { title: 'T' }),
  deleteConversation: (c) => c.deleteConversation('w1', 'thread-1'),
  listSkills: (c) => c.listSkills('w1'),
  listSkillOverrides: (c) => c.listSkillOverrides('w1'),
  overrideSkill: (c) => c.overrideSkill('novelty-check', { scope: 'user' }),
  skillDiff: (c) => c.skillDiff('novelty-check', 'user', 'w1'),
  keepSkill: (c) => c.keepSkill('novelty-check', { scope: 'user' }),
  skillScripts: (c) => c.skillScripts('my-runner', 'user', 'w1'),
  confirmSkillScripts: (c) => c.confirmSkillScripts('my-runner', { scope: 'user', expected_sha256: 'a'.repeat(64) }),
  revokeSkillScripts: (c) => c.revokeSkillScripts('my-runner', 'user', 'w1'),
  listRuns: (c) => c.listRuns('w1', { point: 'P0001' }),
  getRun: (c) => c.getRun('w1', 'R0001'),
  listExperiments: (c) => c.listExperiments('w1'),
  markRun: (c) => c.markRun('w1', 'R0001', { mark: 'for_paper', revision: 1 }),
  importRun: (c) => c.importRun('w1', { path: '/data/run-1', title: 'Sweep' }),
  getRunCurves: (c) => c.getRunCurves('w1', 'R0001', ['acc']),
  listLedger: (c) => c.listLedger('w1', { metric: 'acc', limit: 200 }),
  listDatasets: (c) => c.listDatasets('w1'),
  getDataset: (c) => c.getDataset('w1', 'D0001'),
  importDataset: (c) => c.importDataset('w1', { path: '/data/mnist', name: 'MNIST', kind: 'raw', license: 'CC-BY-SA-3.0' }),
  registerDataset: (c) => c.registerDataset('w1', { path: 'data/processed/features', name: 'Features' }),
  updateDataset: (c) => c.updateDataset('w1', 'D0001', { revision: 1, license: 'MIT' }),
  rehashDataset: (c) => c.rehashDataset('w1', 'D0001'),
  removeDataset: (c) => c.removeDataset('w1', 'D0001'),
  getDataManifest: (c) => c.getDataManifest('w1'),
  refreshDataManifest: (c) => c.refreshDataManifest('w1'),
  checkDataFiles: (c) => c.checkDataFiles('w1'),
  listFigures: (c) => c.listFigures('w1'),
  getFigure: (c) => c.getFigure('w1', 'acc.pdf'),
  registerFigure: (c) => c.registerFigure('w1', 'loss.png', { generator: 'code', script: 'analysis/plot.py', runs: ['R0002'] }),
  createChart: (c) => c.createChart('w1', { name: 'acc', metrics: ['acc'], runs: ['R0002'], kind: 'bar' }),
  redrawChart: (c) => c.redrawChart('w1', 'acc.pdf', { width_mm: 88 }),
  listTables: (c) => c.listTables('w1'),
  getTable: (c) => c.getTable('w1', 'main'),
  createTable: (c) => c.createTable('w1', { name: 'main', metrics: ['acc'], paper: 'W0001' }),
  exportRepro: (c) => c.exportRepro('w1', { paper: 'W0001', zip: true, include_code: true }),
  listPapers: (c) => c.listPapers('w1', true),
  createPaper: (c) => c.createPaper('w1', { title: 'T', points: ['P0001'] }),
  getPaper: (c) => c.getPaper('w1', 'W0001'),
  markPaper: (c) => c.markPaper('w1', 'W0001', { action: 'confirm_outline' }),
  getPaperGates: (c) => c.getPaperGates('w1', 'W0001'),
  buildPaper: (c) => c.buildPaper('w1', 'W0001'),
  listPaperTemplates: (c) => c.listPaperTemplates('w1', { venue: 'venue/iclr', language: 'en' }),
  setTemplateVenues: (c) => c.setTemplateVenues('w1', 'my-conf', ['venue/iclr']),
  addPaperTemplate: (c) => c.addPaperTemplate('w1', { name: 'conf-2027.zip', content_base64: 'UEsDBA==', venue: 'venue/iclr' }),
  getPaperTemplate: (c) => c.getPaperTemplate('w1', 'conf-2027'),
  tryPaperTemplate: (c) => c.tryPaperTemplate('w1', 'conf-2027'),
  deletePaperTemplate: (c) => c.deletePaperTemplate('w1', 'conf-2027'),
  acceptPaperFormat: (c) => c.acceptPaperFormat('w1', 'W0001', { gate: 'not_anonymous', reason: 'checked', revision: 7 }),
  setPaperFormat: (c) => c.setPaperFormat('w1', 'W0001', { page_limit: 10, page_limit_counts: 'all', toml_sha256: 'a'.repeat(64) }),
  exportPaperWord: (c) => c.exportPaperWord('w1', 'W0001'),
  getPaperWordReport: (c) => c.getPaperWordReport('w1', 'W0001'),
  getPaperBuildLog: (c) => c.getPaperBuildLog('w1', 'W0001'),
  lintPaperNumbers: (c) => c.lintPaperNumbers('w1', 'W0001'),
  citeCheckPaper: (c) => c.citeCheckPaper('w1', 'W0001'),
  listPaperSections: (c) => c.listPaperSections('w1', 'W0001'),
  getPaperSection: (c) => c.getPaperSection('w1', 'W0001', 'introduction'),
  getPaperAiUse: (c) => c.getPaperAiUse('w1', 'W0001'),
  startPaperWriting: (c) => c.startPaperWriting('w1', 'W0001'),
  getPaperOutline: (c) => c.getPaperOutline('w1', 'W0001'),
  paperOutlineAction: (c) => c.paperOutlineAction('w1', 'W0001', { action: 'confirm' }),
  savePaperOutline: (c) => c.savePaperOutline('w1', 'W0001', { markdown: '# O', sha256: 'a'.repeat(64) }),
  listReferenceProposals: (c) => c.listReferenceProposals('w1', 'W0001'),
  acceptReference: (c) => c.acceptReference('w1', 'W0001', 'RP1', 1),
  dismissReference: (c) => c.dismissReference('w1', 'W0001', 'RP1'),
  listReferences: (c) => c.listReferences('w1', 'citable'),
  getReference: (c) => c.getReference('w1', 'vaswani2017attention'),
  addReference: (c) => c.addReference('w1', { text: '10.1000/x' }),
  referencesFromPoints: (c) => c.referencesFromPoints('w1', ['P0001']),
  checkRetractions: (c) => c.checkRetractions('w1', { paper: 'W0001' }),
  previewReferenceImport: (c) => c.previewReferenceImport('w1', 'VFkgIC0gSk9VUg=='),
  importReferences: (c) => c.importReferences('w1', { content_base64: 'VFkgIC0gSk9VUg==', sha256: 'a'.repeat(64) }),
  verifyReferences: (c) => c.verifyReferences('w1', ['smith2020']),
  confirmReference: (c) => c.confirmReference('w1', 'smith2020', 'checked the proceedings', 1),
  removeReference: (c) => c.removeReference('w1', 'smith2020', 1),
  fetchFulltext: (c) => c.fetchFulltext('w1', 'smith2020', { prefer: 'source' }),
  readFulltext: (c) => c.readFulltext('w1', 'smith2020'),
  startPaperReview: (c) => c.startPaperReview('w1', 'W0001', { rounds: 1 }),
  listPaperReviews: (c) => c.listPaperReviews('w1', 'W0001'),
  getPaperReview: (c) => c.getPaperReview('w1', 'W0001', 'latest'),
  acceptPaperReview: (c) => c.acceptPaperReview('w1', 'W0001', { reason: 'checked' }),
  getPaperCiteSupport: (c) => c.getPaperCiteSupport('w1', 'W0001'),
  startPaperCiteSupport: (c) => c.startPaperCiteSupport('w1', 'W0001', { refresh: false }),
  getPaperValues: (c) => c.getPaperValues('w1', 'W0001'),
  writePaperValues: (c) => c.writePaperValues('w1', 'W0001'),
  getExternalReviewPlan: (c) => c.getExternalReviewPlan('w1'),
  reviewExternal: (c) => c.reviewExternal('w1', { path: '/tmp/manuscript.pdf' }),
};

describe('client endpoints vs openapi.json', () => {
  const seen: { method: string; url: string }[] = [];
  const fetch: FetchLike = async (url, init) => {
    seen.push({ method: init.method ?? 'GET', url });
    return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
  };
  const client = createClient({ fetch });

  it('speaks the API version of the server', () => {
    expect(spec.info.summary).toContain(`(api_version ${SUPPORTED_API_VERSION})`);
  });

  it('covers every client method', () => {
    const methods = Object.entries(client)
      .filter(
        ([name, v]) =>
          typeof v === 'function' &&
          !['request', 'chatUrl', 'packDownloadUrl', 'paperPdfUrl', 'paperWordUrl', 'paperTemplateSampleUrl', 'figurePreviewUrl', 'reproDownloadUrl', 'planSheetUrl'].includes(name),
      )
      .map(([name]) => name)
      .sort();
    expect(Object.keys(CALLS).sort()).toEqual(methods);
  });

  it('calls only endpoints the server declares', async () => {
    for (const call of Object.values(CALLS)) await call(client);
    const missing = seen
      .filter(({ method, url }) => !findOperation(method, url))
      .map(({ method, url }) => `${method} ${url.split('?')[0]}`)
      .filter((op) => !PENDING.has(op));
    expect(missing).toEqual([]);
    // chat (AG-UI) is called by @ag-ui/client with this URL
    expect(findOperation('POST', client.chatUrl('w1'))).not.toBeNull();
    // writing-package and PDF downloads are plain links
    expect(findOperation('GET', client.packDownloadUrl('w1', 'writing-pack-P0001-20261128-120000.zip'))).not.toBeNull();
    expect(findOperation('GET', client.paperPdfUrl('w1', 'W0001'))).not.toBeNull();
    expect(findOperation('GET', client.paperTemplateSampleUrl('w1', 'conf-2027'))).not.toBeNull();
    expect(findOperation('GET', client.paperWordUrl('w1', 'W0001'))).not.toBeNull();
    expect(findOperation('GET', client.planSheetUrl('w1', 'P0001', { locale: 'en' }))).not.toBeNull();
    // figure previews and reproduction-package downloads are plain links / images
    expect(findOperation('GET', client.figurePreviewUrl('w1', 'acc.pdf'))).not.toBeNull();
    expect(findOperation('GET', client.reproDownloadUrl('w1', 'repro-W0001-20261204-120000.zip'))).not.toBeNull();
    // SSE stream (sse.ts)
    expect(findOperation('GET', '/api/workspaces/w1/events')).not.toBeNull();
  });
});
