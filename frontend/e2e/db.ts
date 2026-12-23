import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const COMPOSE_FILE = fileURLToPath(new URL('../../docker-compose.e2e.yml', import.meta.url));
const COMPOSE_ARGS = ['compose', '-p', 'fellow-travelers-e2e', '-f', COMPOSE_FILE];

function runCompose(args: string[]): string {
  return execFileSync('docker', [...COMPOSE_ARGS, ...args], { encoding: 'utf8' });
}

/** Экранирование строкового литерала для SQL в тестовых запросах. */
export function sqlLiteral(value: string): string {
  return `'${value.replace(/'/g, "''")}'`;
}

/** Читает строки из E2E-БД через psql в контейнере db (JSON-агрегат). */
export function queryDb<T>(sql: string): T[] {
  const query = `SELECT coalesce(json_agg(row_to_json(t)), '[]'::json) FROM (${sql}) t`;
  const output = execFileSync(
    'docker',
    [
      ...COMPOSE_ARGS,
      'exec',
      '-T',
      'db',
      'psql',
      '-U',
      'e2e',
      '-d',
      'fellow_travelers_e2e_test',
      '-X',
      '-q',
      '-A',
      '-t',
      '-c',
      query,
    ],
    { encoding: 'utf8' },
  );
  const trimmed = output.trim();
  return JSON.parse(trimmed || '[]') as T[];
}

export function queryOneDb<T>(sql: string): T | undefined {
  return queryDb<T>(sql)[0];
}

/** Приостанавливает воркер, чтобы успеть проверить pending-задание в background_jobs. */
export function pauseWorker(): void {
  runCompose(['pause', 'worker']);
}

export function resumeWorker(): void {
  runCompose(['unpause', 'worker']);
}
