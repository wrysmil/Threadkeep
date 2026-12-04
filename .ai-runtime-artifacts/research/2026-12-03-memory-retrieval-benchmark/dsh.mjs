import { readFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { register } from 'node:module';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const [modules, executable, storePath] = process.argv.slice(2);
const sourceUrl = pathToFileURL(join(modules, 'dsh-mnemon-source-memory-spaces/lib/index.js')).href;
// Expose the installed service to this benchmark without editing the package.
const hook = `export async function load(url, context, nextLoad) {
  const result = await nextLoad(url, context);
  if (url !== ${JSON.stringify(sourceUrl)}) return result;
  return { ...result, source: String(result.source) + '\\nexport { MemorySpacesService };' };
}`;
register(`data:text/javascript,${encodeURIComponent(hook)}`, import.meta.url);
const { MemorySpacesService, resolveRecallQuality } = await import(sourceUrl);
const providerUrl = pathToFileURL(join(modules, 'dsh-mnemon-provider-mnemon-native/lib/index.js')).href;
const { MnemonNativeProvider, descriptor } = await import(providerUrl);

const runner = {
  async runJson(args, { store }) {
    const result = spawnSync(executable, ['--data-dir', storePath, '--store', store, ...args], {
      encoding: 'utf8', timeout: 15000, maxBuffer: 8 * 1024 * 1024,
    });
    if (result.error) throw result.error;
    if (result.status !== 0) throw new Error(result.stderr || result.stdout);
    return JSON.parse(result.stdout);
  },
};
const provider = new MnemonNativeProvider(runner, { defaultRecallLimit: 10 });
const body = { id: 'default', name: 'Benchmark', active: true, provider: descriptor };
const service = new MemorySpacesService(
  runner,
  { defaultRecallLimit: 10, recallQuality: resolveRecallQuality() },
  { active: () => [body], providerRegistryPath: storePath },
  undefined,
  { create: () => new Map([[descriptor.id, provider]]) },
);

const input = JSON.parse(readFileSync(0, 'utf8'));
const rows = {};
for (const [caseId, query] of Object.entries(input)) {
  const response = await service.search({ query, limit: 5, inspect: true });
  if (response.sources.some(({ status }) => status === 'unavailable' || status === 'unsupported')) {
    throw new Error(`${caseId}: ${JSON.stringify(response.sources)}`);
  }
  rows[caseId] = response.results.map(({ content, score, relevanceTier }) => ({ content, score, relevanceTier }));
}
await service.dispose();
process.stdout.write(JSON.stringify(rows));
