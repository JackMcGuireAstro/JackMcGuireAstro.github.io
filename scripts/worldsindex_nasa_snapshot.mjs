// Which NASA PS + PSCompPars snapshot the release is built from. The builder's promotion gate moves the pointer
// data/snapshots/nasa/ACTIVE.json (since 2026-12-10); its atlas follows it, so the evidence rows must too.
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';

export const LEGACY_NASA_DIRECTORY = '2026-08-23-full';

/** The folder under data/snapshots/nasa; the frozen one for a builder state saved before the pointer existed. A bad pointer stops the build. */
export async function activeNasaDirectory(sourceRoot) {
  const text = await readFile(join(sourceRoot, 'data/snapshots/nasa/ACTIVE.json'), 'utf8').catch((error) => { if (error.code === 'ENOENT') return null; throw error; });
  if (text === null) return LEGACY_NASA_DIRECTORY;
  const pointer = JSON.parse(text);
  if (pointer.schemaVersion !== 'worldsindex-active-snapshot.v1' || pointer.sourceId !== 'nasa') throw new Error('Unsupported active-snapshot pointer for nasa');
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(pointer.directory ?? '')) throw new Error(`Active NASA snapshot directory is not a plain directory name: ${pointer.directory}`);
  return pointer.directory;
}
