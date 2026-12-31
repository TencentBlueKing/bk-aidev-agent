import { baseCatalog, defineUICatalog, exportAgentContract, validateUISpec } from '@blueking/chat-x/generative-ui/catalog';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

import { monitorDefinition } from './monitor-definition.mts';

const [outDir] = process.argv.slice(2);
if (!outDir) {
  throw new Error('用法：node export-contract.mjs <输出目录>');
}
const catalog = defineUICatalog({ ...monitorDefinition, extends: [baseCatalog] });
const fixture = JSON.parse(await readFile(new URL('./alarm-spec.json', import.meta.url), 'utf8'));
const spec = validateUISpec(catalog, fixture);
if (!spec.success) throw new Error(spec.error);
const contract = exportAgentContract(catalog, { exampleSpec: spec.data });
await mkdir(outDir, { recursive: true });
await Promise.all([
  writeFile(join(outDir, 'catalog.json'), `${JSON.stringify(contract.catalog, null, 2)}\n`),
  writeFile(join(outDir, 'spec.schema.json'), `${JSON.stringify(contract.schema, null, 2)}\n`),
  writeFile(join(outDir, 'prompt.md'), `${contract.prompt}\n`),
]);
