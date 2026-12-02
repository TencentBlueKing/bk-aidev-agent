import { bkuiCatalog } from '@blueking/chat-x/generative-ui/bkui/catalog';
import { defineUICatalog, exportAgentContract, validateUICard } from '@blueking/chat-x/generative-ui/catalog';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

import { monitorDefinition } from './monitor-definition.mts';

const [transport, outDir] = process.argv.slice(2);
if (!['markdown', 'ag-ui'].includes(transport) || !outDir) {
  throw new Error('用法：node export-contract.mjs <markdown|ag-ui> <输出目录>');
}
const catalog = defineUICatalog({ ...monitorDefinition, extends: [bkuiCatalog] });
const fixture = JSON.parse(await readFile(new URL('./alarm-card.json', import.meta.url), 'utf8'));
const card = validateUICard(catalog, fixture);
if (!card.success) throw new Error(card.error);
const contract = exportAgentContract(catalog, { transport, exampleCard: card.data });
await mkdir(outDir, { recursive: true });
await Promise.all([
  writeFile(join(outDir, 'catalog.json'), `${JSON.stringify(contract.catalog, null, 2)}\n`),
  writeFile(join(outDir, 'card.schema.json'), `${JSON.stringify(contract.schema, null, 2)}\n`),
  writeFile(join(outDir, 'prompt.md'), `${contract.prompt}\n`),
]);
