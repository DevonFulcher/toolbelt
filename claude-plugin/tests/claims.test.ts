import { describe, expect, mock, test } from 'claude-code/testing'
import type { Engine } from 'claude-code/testing'
import type { On } from 'claude-code'

const HOME = '/home/dev/.toolbelt'
const CLAIMS = `${HOME}/claims`
const ACTIVITY = `${HOME}/activity`
const WORK = '/g'
const SESSION = 'sess-1'
const TASK_CLAIM = 'mcp__toolbelt-claims__task_claim'
const T0 = Date.parse('2026-01-01T00:00:00.000Z')

// Copy of schema/claim.schema.json (a test cannot import a .json file; the Python side validates
// against the file). Keep the two identical.
const claimSchema = {
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://toolbelt.local/schemas/claim.v1.schema.json",
  "title": "toolbelt claim file, contract v1",
  "description": "One file per holder at $TOOLBELT_HOME/claims/<holder>.json. A holder is live iff now < updated_at + ttl_seconds and, when pid and process_started_at are present, the writer process still exists with that start time (checked on the local machine). ttl_seconds 0 is how the writer ends a holder it cannot delete (an immediately expired tombstone with no claims).",
  "type": "object",
  "additionalProperties": false,
  "required": [
    "version",
    "holder",
    "kind",
    "session_id",
    "agent_id",
    "link",
    "state",
    "started_at",
    "updated_at",
    "ttl_seconds",
    "claims"
  ],
  "properties": {
    "version": {
      "const": 1
    },
    "holder": {
      "type": "string",
      "pattern": "^[A-Za-z0-9._-]+$"
    },
    "kind": {
      "const": "agent"
    },
    "session_id": {
      "type": [
        "string",
        "null"
      ]
    },
    "agent_id": {
      "type": [
        "string",
        "null"
      ]
    },
    "link": {
      "type": [
        "string",
        "null"
      ]
    },
    "state": {
      "enum": [
        "working",
        "idle",
        "blocked"
      ]
    },
    "started_at": {
      "$ref": "#/$defs/timestamp"
    },
    "updated_at": {
      "$ref": "#/$defs/timestamp"
    },
    "ttl_seconds": {
      "type": "integer",
      "minimum": 0
    },
    "pid": {
      "type": "integer",
      "minimum": 1
    },
    "process_started_at": {
      "$ref": "#/$defs/timestamp"
    },
    "activity": {
      "description": "What the holder is running: the tool call in flight (open true), else the last that ended. Optional, no part of liveness: a reader that does not know it ignores it.",
      "type": "object",
      "additionalProperties": false,
      "required": [
        "tool",
        "detail",
        "since",
        "open"
      ],
      "properties": {
        "tool": {
          "type": "string"
        },
        "detail": {
          "type": "string"
        },
        "since": {
          "$ref": "#/$defs/timestamp"
        },
        "open": {
          "type": "boolean"
        }
      }
    },
    "claims": {
      "type": "array",
      "items": {
        "oneOf": [
          {
            "$ref": "#/$defs/worktree_claim"
          },
          {
            "$ref": "#/$defs/ref_claim"
          }
        ]
      }
    }
  },
  "$defs": {
    "timestamp": {
      "type": "string",
      "pattern": "^\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(\\.\\d+)?Z$"
    },
    "worktree_claim": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "kind",
        "path",
        "touched_at"
      ],
      "properties": {
        "kind": {
          "const": "worktree"
        },
        "path": {
          "type": "string",
          "pattern": "^/.+"
        },
        "touched_at": {
          "$ref": "#/$defs/timestamp"
        }
      }
    },
    "ref_claim": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "kind",
        "ref",
        "touched_at"
      ],
      "properties": {
        "kind": {
          "const": "ref"
        },
        "ref": {
          "type": "string",
          "minLength": 1
        },
        "touched_at": {
          "$ref": "#/$defs/timestamp"
        }
      }
    }
  }
}

// ---- a JSON schema validator for the subset the contract schema uses ----

type Schema = Record<string, unknown>

function validate(schema: Schema, value: unknown, root: Schema, path = '$'): string[] {
  const ref = schema['$ref']
  if (typeof ref === 'string') {
    const target = ref.replace('#/', '').split('/').reduce<unknown>((node, key) => (node as Schema)[key], root)
    return validate(target as Schema, value, root, path)
  }
  const errors: string[] = []
  const kindOf = (v: unknown): string =>
    v === null ? 'null' : Array.isArray(v) ? 'array' : Number.isInteger(v) ? 'integer' : typeof v
  if ('const' in schema && value !== schema['const']) errors.push(`${path}: not const ${String(schema['const'])}`)
  if ('enum' in schema && !(schema['enum'] as unknown[]).includes(value)) errors.push(`${path}: not in enum`)
  if ('type' in schema) {
    const types = ([] as string[]).concat(schema['type'] as string | string[])
    const kind = kindOf(value)
    const matches = types.includes(kind) || (kind === 'integer' && types.includes('number'))
    if (!matches) errors.push(`${path}: type ${kind} not in ${types.join('|')}`)
  }
  if (typeof value === 'string') {
    if (typeof schema['pattern'] === 'string' && !new RegExp(schema['pattern']).test(value)) {
      errors.push(`${path}: ${value} does not match ${schema['pattern']}`)
    }
    if (typeof schema['minLength'] === 'number' && value.length < schema['minLength']) errors.push(`${path}: too short`)
  }
  if (typeof value === 'number' && typeof schema['minimum'] === 'number' && value < schema['minimum']) {
    errors.push(`${path}: below minimum`)
  }
  if (Array.isArray(value) && schema['items'] !== undefined) {
    value.forEach((item, i) => errors.push(...validate(schema['items'] as Schema, item, root, `${path}[${i}]`)))
  }
  if (Array.isArray(schema['oneOf'])) {
    const passing = (schema['oneOf'] as Schema[]).filter(s => validate(s, value, root, path).length === 0)
    if (passing.length !== 1) errors.push(`${path}: matches ${passing.length} of oneOf`)
  }
  if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
    const object = value as Record<string, unknown>
    const props = (schema['properties'] ?? {}) as Record<string, Schema>
    for (const key of (schema['required'] ?? []) as string[]) {
      if (!(key in object)) errors.push(`${path}: missing ${key}`)
    }
    for (const [key, item] of Object.entries(object)) {
      const sub = props[key]
      if (sub !== undefined) errors.push(...validate(sub, item, root, `${path}.${key}`))
      else if (schema['additionalProperties'] === false) errors.push(`${path}: unexpected ${key}`)
    }
  }
  return errors
}

// ---- a world beneath the plugin: env, clock, fs, session, ui ----

type Doc = {
  holder: string
  session_id: string | null
  agent_id: string | null
  link: string | null
  state: string
  started_at: string
  updated_at: string
  ttl_seconds: number
  pid?: number
  process_started_at?: string
  activity?: { tool: string; detail: string; since: string; open: boolean }
  claims: { kind: string; path?: string; ref?: string; touched_at: string }[]
}

type ActivityCall = {
  tool: string
  detail: string
  started_at: string
  duration_ms: number
  blocked_ms: number
  ok: boolean | null
  unended: boolean
  worktree: string | null
  background: boolean
  delegated: boolean
}

type Chunk = {
  version: number
  holder: string
  session_id: string
  agent_id: string | null
  turn_id: string
  seq: number
  final: boolean
  started_at: string
  ended_at: string | null
  reason: string | null
  totals: { wall_ms: number; tool_ms: number; delegated_ms: number; blocked_ms: number; model_ms: number } | null
  calls: ActivityCall[]
}

type World = {
  files: Map<string, Doc>
  writes: Doc[]
  chunks: Chunk[]
  statuses: (string | undefined)[]
  clock: ReturnType<typeof mock.clock>
  revoke: (holder: string, entries: unknown[]) => void
  failWrites: () => void
}

// how long a test's tool call takes, by the text it carries
const delays = new Map<string, number>()
// commands the world refuses
const denied = new Set<string>()

const EDIT = (file_path: string, agentId?: string) =>
  ({ tool: 'Edit', file_path, old_string: 'a', new_string: 'b', agentId }) as never

function world(
  on: On,
  env: Record<string, string> = {
    TOOLBELT_HOME: HOME,
    GIT_PROJECTS_WORKDIR: WORK,
    CLAUDE_CODE_HOST_SESSION_ID: 'local_abc',
    HOME: '/home/dev',
  },
  cwd = '/g/toolbelt',
  // what `sh -c 'echo $PPID; ps -o lstart= -p $PPID'` prints; null: the command fails
  processOutput: string | null = '4242\nWed Jan  1 00:00:00 2026\n',
): World {
  const files = new Map<string, Doc>()
  const writes: Doc[] = []
  const chunks: Chunk[] = []
  const statuses: (string | undefined)[] = []
  const revoked = new Map<string, string>()
  let isFailing = false
  const clock = mock.clock(on, { now: T0 })
  mock.env(on, env)
  on('session.id', () => ({ value: SESSION }))
  on('session.cwd', () => ({ value: cwd }))
  on('tool.register', () => ({ value: { tool: TASK_CLAIM } }))
  on('ui.log', () => ({ value: undefined }))
  on('ui.status', (_$, e) => {
    statuses.push(e.text)
    return { value: undefined }
  })
  on('fs.write', (_$, e) => {
    if (isFailing) return { deny: 'EROFS' }
    if (e.path.startsWith(`${ACTIVITY}/`)) {
      chunks.push(JSON.parse(e.text) as Chunk)
      return { value: undefined }
    }
    const doc = JSON.parse(e.text) as Doc
    expect(validate(claimSchema as Schema, doc, claimSchema as Schema)).toEqual([])
    files.set(e.path, doc)
    writes.push(doc)
    return { value: undefined }
  })
  on('fs.read', (_$, e) => {
    const text = revoked.get(e.path)
    return text === undefined ? { deny: 'ENOENT' } : { value: text }
  })
  on('process.run', () => {
    if (processOutput === null) return { deny: 'no sh' }
    return { value: { exitCode: 0, stdout: processOutput, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('tool.call', async (_$, e) => {
    // a test makes a call take time with delay(): keyed by what the call says
    const fields = e as unknown as Record<string, unknown>
    const key = String(fields['command'] ?? fields['prompt'] ?? fields['pattern'] ?? '')
    // a refused or failed call returns with isError set, as the engine's results do
    if (denied.has(key)) return { result: 'Error: blocked by a hook', text: 'blocked by a hook', isError: true }
    const ms = delays.get(key) ?? 0
    if (ms > 0) await new Promise(resolve => setTimeout(resolve, ms))
    return { result: 'ok' }
  })
  on('session.start', () => ({ cwd }))
  on('session.end', (_$, e) => ({ sessionId: e.sessionId }))
  on('turn.start', (_$, e) => ({ turnId: e.turnId }))
  on('turn.complete', () => ({ text: '' }))
  for (const name of [
    'classic.PermissionRequest',
    'classic.Notification',
    'classic.SubagentStart',
    'classic.SubagentStop',
    'classic.PostToolUse',
    'classic.PostToolUseFailure',
    'classic.PermissionDenied',
    'classic.CwdChanged',
  ] as const) {
    on(name, () => ({}) as never)
  }
  return {
    files,
    writes,
    chunks,
    statuses,
    clock,
    revoke: (holder, entries) =>
      revoked.set(`${CLAIMS}/revoked/${holder}.json`, JSON.stringify({ version: 1, holder, revoked: entries })),
    failWrites: () => {
      isFailing = true
    },
  }
}

const mainDoc = (w: World): Doc => {
  const doc = w.files.get(`${CLAIMS}/${SESSION}.json`)
  if (doc === undefined) throw new Error(`no main claim file; wrote ${[...w.files.keys()].join(', ')}`)
  return doc
}

const claimed = (doc: Doc): string[] => doc.claims.map(c => c.path ?? c.ref ?? '').sort()

async function startTurn($: Engine, w: World): Promise<void> {
  await $.session.start({ cwd: '/g/toolbelt' } as never)
  await $.turn.start({ text: 'go', turnId: 't1' })
  await w.clock.settle()
}

async function endTurn($: Engine, w: World, reason: 'answer' | 'error' | 'aborted' = 'answer'): Promise<void> {
  await $.turn.complete({ answer: '', durationMs: 1, isAborted: reason === 'aborted', turnId: 't1', reason } as never)
  await w.clock.settle()
}

describe('worktree resolution', () => {
  test('claims <root>/<repo>/<name> for writes at any depth, nothing outside', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(EDIT('/g/wt/repo/feature/src/deep/a.ts'))
    await $.tool.call(EDIT('/g/wt/repo/feature/README.md'))
    await $.tool.call(EDIT('/g/wt/repo/other/a.ts'))
    await $.tool.call(EDIT('/g/toolbelt/src/a.ts'))
    await $.tool.call(EDIT('/g/wt-extra/repo/feature/a.ts'))
    await $.tool.call(EDIT('/g/wtrepo/feature/a.ts'))
    await $.tool.call(EDIT('/g/wt/repo/lonely.txt'))
    await $.tool.call(EDIT('relative/path.ts'))
    await w.clock.settle()
    expect(claimed(mainDoc(w))).toEqual(['/g/wt/repo/feature', '/g/wt/repo/other'])
  })

  test('a repo whose name starts like another is its own worktree root', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(EDIT('/g/wt/repo-other/x/a.ts'))
    await $.tool.call(EDIT('/g/wt/repo/x/a.ts'))
    await w.clock.settle()
    expect(claimed(mainDoc(w))).toEqual(['/g/wt/repo-other/x', '/g/wt/repo/x'])
  })

  test('dot segments cannot climb out of a worktree', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(EDIT('/g/wt/repo/feature/../../../toolbelt/a.ts'))
    await w.clock.settle()
    expect(w.files.size).toBe(1)
    expect(claimed(mainDoc(w))).toEqual([])
  })

  test('falls back to the first /wt/ segment without GIT_PROJECTS_WORKDIR', async ($, on) => {
    const w = world(on, { TOOLBELT_HOME: HOME })
    await startTurn($, w)
    await $.tool.call(EDIT('/Users/dev/code/wt/repo/feature/a.ts'))
    await w.clock.settle()
    expect(claimed(mainDoc(w))).toEqual(['/Users/dev/code/wt/repo/feature'])
  })

  test('NotebookEdit claims, Read does not', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call({ tool: 'NotebookEdit', notebook_path: '/g/wt/repo/nb/a.ipynb', new_source: 'x' } as never)
    await $.tool.call({ tool: 'Read', file_path: '/g/wt/repo/read-only/a.ts' } as never)
    await w.clock.settle()
    expect(claimed(mainDoc(w))).toEqual(['/g/wt/repo/nb'])
  })

  test('Bash claims its working directory and a leading cd', async ($, on) => {
    const w = world(on, undefined, '/g/wt/repo/feature/sub')
    await startTurn($, w)
    await $.tool.call({ tool: 'Bash', command: 'ls' } as never)
    await $.tool.call({ tool: 'Bash', command: 'cd /g/wt/repo/second && make test' } as never)
    await $.tool.call({ tool: 'Bash', command: 'git -C /g/wt/repo/third status' } as never)
    await w.clock.settle()
    expect(claimed(mainDoc(w))).toEqual(['/g/wt/repo/feature', '/g/wt/repo/second', '/g/wt/repo/third'])
  })

  test('Bash in the main checkout claims nothing', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call({ tool: 'Bash', command: 'ls' } as never)
    await w.clock.settle()
    expect(claimed(mainDoc(w))).toEqual([])
  })
})

describe('turn scope and state', () => {
  test('working then idle claims nothing, the next turn starts empty', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    expect(mainDoc(w)).toMatchObject({ state: 'working', ttl_seconds: 180, claims: [] })
    await $.tool.call(EDIT('/g/wt/repo/a/f.ts'))
    await w.clock.settle()
    expect(mainDoc(w)).toMatchObject({ state: 'working', ttl_seconds: 180 })
    expect(claimed(mainDoc(w))).toEqual(['/g/wt/repo/a'])

    await endTurn($, w)
    expect(mainDoc(w)).toMatchObject({ state: 'idle', ttl_seconds: 1800, claims: [] })

    await $.turn.start({ text: 'again', turnId: 't2' })
    await w.clock.settle()
    expect(mainDoc(w)).toMatchObject({ state: 'working', ttl_seconds: 180, claims: [] })
    await $.tool.call(EDIT('/g/wt/repo/b/f.ts'))
    await w.clock.settle()
    expect(claimed(mainDoc(w))).toEqual(['/g/wt/repo/b'])
  })

  test('an idle holder that touches a worktree again claims only the new touch', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(EDIT('/g/wt/repo/a/f.ts'))
    await w.clock.settle()
    await endTurn($, w)
    await $.classic.Notification({ message: 'm', notification_type: 'idle_prompt' } as never)
    await w.clock.settle()
    expect(mainDoc(w)).toMatchObject({ state: 'idle', claims: [] })

    await $.tool.call(EDIT('/g/wt/repo/b/f.ts'))
    await w.clock.settle()
    expect(mainDoc(w)).toMatchObject({ state: 'working', ttl_seconds: 180 })
    expect(claimed(mainDoc(w))).toEqual(['/g/wt/repo/b'])

    await endTurn($, w)
    expect(mainDoc(w)).toMatchObject({ state: 'idle', claims: [] })
  })

  test('a blocked holder keeps its claims', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(EDIT('/g/wt/repo/a/f.ts'))
    await $.classic.PermissionRequest({ tool_name: 'Bash', tool_input: {}, permission_suggestions: [] } as never)
    await w.clock.settle()
    expect(mainDoc(w).state).toBe('blocked')
    expect(claimed(mainDoc(w))).toEqual(['/g/wt/repo/a'])
  })

  test('a failed or aborted turn is a turn end', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await endTurn($, w, 'error')
    expect(mainDoc(w).state).toBe('idle')
    await $.turn.start({ text: 'again', turnId: 't2' })
    await w.clock.settle()
    await endTurn($, w, 'aborted')
    expect(mainDoc(w)).toMatchObject({ state: 'idle', ttl_seconds: 1800 })
  })

  test('a permission prompt blocks and the next tool result resumes', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.classic.PermissionRequest({ tool_name: 'Bash', tool_input: {}, permission_suggestions: [] } as never)
    await w.clock.settle()
    expect(mainDoc(w)).toMatchObject({ state: 'blocked', ttl_seconds: 1800 })
    await $.classic.PostToolUse({ tool_name: 'Bash', tool_input: {}, tool_response: {}, tool_use_id: 'u' } as never)
    await w.clock.settle()
    expect(mainDoc(w)).toMatchObject({ state: 'working', ttl_seconds: 180 })
  })

  test('a permission notification blocks while working only', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.classic.Notification({ message: 'm', notification_type: 'permission_prompt' } as never)
    await w.clock.settle()
    expect(mainDoc(w).state).toBe('blocked')
    await $.classic.PermissionDenied({ tool_name: 'Bash', tool_input: {}, tool_use_id: 'u', reason: 'r' } as never)
    await w.clock.settle()
    expect(mainDoc(w).state).toBe('working')
    await endTurn($, w)
    await $.classic.Notification({ message: 'm', notification_type: 'idle_prompt' } as never)
    await w.clock.settle()
    expect(mainDoc(w).state).toBe('idle')
  })

  test('the file carries the contract fields', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    expect(mainDoc(w)).toMatchObject({
      holder: SESSION,
      session_id: SESSION,
      agent_id: null,
      link: 'claude://claude.ai/epitaxy/local_abc',
    })
    expect(Date.parse(mainDoc(w).updated_at)).toBeGreaterThanOrEqual(Date.parse(mainDoc(w).started_at))
  })

  test('every file records the Claude process: pid and its start time as ISO', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.classic.SubagentStart({ agent_id: 'ag', agent_type: 'general-purpose' } as never)
    await w.clock.settle()
    expect(mainDoc(w)).toMatchObject({ pid: 4242, process_started_at: '2026-01-01T00:00:00.000Z' })
    expect(w.files.get(`${CLAIMS}/${SESSION}.ag.json`)).toMatchObject({
      pid: 4242,
      process_started_at: '2026-01-01T00:00:00.000Z',
    })
  })

  test('both process fields are left out when the command fails', async ($, on) => {
    const w = world(on, undefined, undefined, null)
    await startTurn($, w)
    expect(mainDoc(w)).not.toHaveProperty('pid')
    expect(mainDoc(w)).not.toHaveProperty('process_started_at')
  })

  test('both process fields are left out when there is no start time', async ($, on) => {
    const w = world(on, undefined, undefined, '4242\n')
    await startTurn($, w)
    expect(mainDoc(w)).not.toHaveProperty('pid')
    expect(mainDoc(w)).not.toHaveProperty('process_started_at')
  })

  test('both process fields are left out when the pid is not a number', async ($, on) => {
    const w = world(on, undefined, undefined, 'abc\nWed Jan  1 00:00:00 2026\n')
    await startTurn($, w)
    expect(mainDoc(w)).not.toHaveProperty('pid')
    expect(mainDoc(w)).not.toHaveProperty('process_started_at')
  })

  test('both process fields are left out when the start time is not a date', async ($, on) => {
    const w = world(on, undefined, undefined, '4242\nnot a date\n')
    await startTurn($, w)
    expect(mainDoc(w)).not.toHaveProperty('pid')
    expect(mainDoc(w)).not.toHaveProperty('process_started_at')
  })

  test('session end leaves an already expired, empty file', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(EDIT('/g/wt/repo/a/f.ts'))
    await w.clock.settle()
    await $.session.end({ reason: 'clear', sessionId: SESSION, resume: { id: SESSION } } as never)
    expect(mainDoc(w)).toMatchObject({ ttl_seconds: 0, claims: [] })
  })
})

describe('heartbeat', () => {
  test('rewrites a working file every 30 seconds and not an idle one', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    const before = w.writes.length
    const first = mainDoc(w).updated_at
    await w.clock.advance(29_000)
    expect(w.writes.length).toBe(before)
    await w.clock.advance(1_000)
    expect(w.writes.length).toBe(before + 1)
    expect(Date.parse(mainDoc(w).updated_at)).toBeGreaterThan(Date.parse(first))
    await w.clock.advance(30_000)
    expect(w.writes.length).toBe(before + 2)

    await endTurn($, w)
    const idle = w.writes.length
    await w.clock.advance(120_000)
    expect(w.writes.length).toBe(idle)
  })

  test('repeat touches of a claimed worktree write nothing', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(EDIT('/g/wt/repo/a/f.ts'))
    await w.clock.settle()
    const count = w.writes.length
    for (let i = 0; i < 20; i += 1) await $.tool.call(EDIT(`/g/wt/repo/a/f${i}.ts`))
    await w.clock.settle()
    expect(w.writes.length).toBe(count)
  })
})

describe('revocation', () => {
  test('drops a claim touched at or before the revocation, keeps a later one', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(EDIT('/g/wt/repo/gone/f.ts'))
    await $.tool.call(EDIT('/g/wt/repo/kept/f.ts'))
    await w.clock.settle()
    expect(claimed(mainDoc(w))).toEqual(['/g/wt/repo/gone', '/g/wt/repo/kept'])
    w.revoke(SESSION, [
      { kind: 'worktree', path: '/g/wt/repo/gone', at: '2999-01-01T00:00:00Z', by: 'tt' },
      { kind: 'worktree', path: '/g/wt/repo/kept', at: '2000-01-01T00:00:00Z', by: 'tt' },
    ])
    await w.clock.advance(30_000)
    expect(claimed(mainDoc(w))).toEqual(['/g/wt/repo/kept'])
  })

  test('revokes refs too, and an emptied revocation list revokes nothing', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call({ tool: TASK_CLAIM, refs: ['T-1', 'T-2'] } as never)
    await w.clock.settle()
    w.revoke(SESSION, [{ kind: 'ref', ref: 'T-1', at: '2999-01-01T00:00:00Z', by: 'tt' }])
    await w.clock.advance(30_000)
    expect(claimed(mainDoc(w))).toEqual(['T-2'])
    w.revoke(SESSION, [])
    await w.clock.advance(30_000)
    expect(claimed(mainDoc(w))).toEqual(['T-2'])
  })
})

describe('subagents and the claim tool', () => {
  test('a subagent has its own holder file, released when it stops', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.classic.SubagentStart({ agent_id: 'ag/1', agent_type: 'general-purpose' } as never)
    await w.clock.settle()
    await $.tool.call(EDIT('/g/wt/repo/sub/f.ts', 'ag/1'))
    await w.clock.settle()
    const sub = w.files.get(`${CLAIMS}/${SESSION}.ag_1.json`)
    expect(sub).toMatchObject({
      holder: `${SESSION}.ag_1`,
      session_id: SESSION,
      agent_id: 'ag/1',
      state: 'working',
    })
    expect(claimed(sub as Doc)).toEqual(['/g/wt/repo/sub'])
    expect(claimed(mainDoc(w))).toEqual([])

    await $.classic.SubagentStop({ agent_id: 'ag/1', agent_type: 'general-purpose', stop_hook_active: false } as never)
    await w.clock.settle()
    expect(w.files.get(`${CLAIMS}/${SESSION}.ag_1.json`)).toMatchObject({ ttl_seconds: 0, claims: [] })
  })

  test('a subagent turn end releases its holder when SubagentStop never comes', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(EDIT('/g/wt/repo/sub/f.ts', 'ag/1'))
    await w.clock.settle()
    const subPath = `${CLAIMS}/${SESSION}.ag_1.json`
    expect(w.files.get(subPath)).toMatchObject({ state: 'working' })

    await $.turn.complete({ answer: '', durationMs: 1, turnId: 't2', reason: 'answer', agentId: 'ag/1' } as never)
    await w.clock.settle()
    expect(w.files.get(subPath)).toMatchObject({ ttl_seconds: 0, claims: [] })
    // the main holder is not touched by a subagent's turn end
    expect(mainDoc(w)).toMatchObject({ state: 'working' })

    await $.tool.call(EDIT('/g/wt/repo/other/f.ts', 'ag/1'))
    await w.clock.settle()
    expect(claimed(w.files.get(subPath) as Doc)).toEqual(['/g/wt/repo/other'])
  })

  test('a main turn end leaves a running subagent claimed and heartbeating', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.classic.SubagentStart({ agent_id: 'ag/1', agent_type: 'general-purpose' } as never)
    await $.tool.call(EDIT('/g/wt/repo/sub/f.ts', 'ag/1'))
    await w.clock.settle()
    const subPath = `${CLAIMS}/${SESSION}.ag_1.json`
    await endTurn($, w)
    expect(mainDoc(w)).toMatchObject({ state: 'idle' })
    expect(w.files.get(subPath)).toMatchObject({ state: 'working', ttl_seconds: 180 })
    expect(claimed(w.files.get(subPath) as Doc)).toEqual(['/g/wt/repo/sub'])

    const before = Date.parse((w.files.get(subPath) as Doc).updated_at)
    await w.clock.advance(60_000)
    expect(Date.parse((w.files.get(subPath) as Doc).updated_at)).toBeGreaterThan(before)
    expect(w.files.get(subPath)).toMatchObject({ ttl_seconds: 180 })

    await $.turn.start({ text: 'again', turnId: 't2' })
    await w.clock.settle()
    expect(claimed(w.files.get(subPath) as Doc)).toEqual(['/g/wt/repo/sub'])

    await $.classic.SubagentStop({ agent_id: 'ag/1', agent_type: 'general-purpose', stop_hook_active: false } as never)
    await w.clock.settle()
    expect(w.files.get(subPath)).toMatchObject({ ttl_seconds: 0, claims: [] })
  })

  test('a subagent that stops inside the main turn is released, and the heartbeat stops after the turn', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.classic.SubagentStart({ agent_id: 'ag/1', agent_type: 'general-purpose' } as never)
    await $.classic.SubagentStop({ agent_id: 'ag/1', agent_type: 'general-purpose', stop_hook_active: false } as never)
    await endTurn($, w)
    expect(w.files.get(`${CLAIMS}/${SESSION}.ag_1.json`)).toMatchObject({ ttl_seconds: 0 })
    const count = w.writes.length
    await w.clock.advance(120_000)
    expect(w.writes.length).toBe(count)
  })

  test('session end releases every subagent', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.classic.SubagentStart({ agent_id: 'ag/1', agent_type: 'general-purpose' } as never)
    await $.tool.call(EDIT('/g/wt/repo/sub/f.ts', 'ag/1'))
    await w.clock.settle()
    await endTurn($, w)
    await $.session.end({ reason: 'clear', sessionId: SESSION, resume: { id: SESSION } } as never)
    expect(w.files.get(`${CLAIMS}/${SESSION}.ag_1.json`)).toMatchObject({ ttl_seconds: 0, claims: [] })
  })

  test('a subagent with no hook event for hours is not dropped: it ends on SubagentStop', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.classic.SubagentStart({ agent_id: 'quiet', agent_type: 'general-purpose' } as never)
    await endTurn($, w)
    await w.clock.advance(5 * 60 * 60_000)
    expect(w.files.get(`${CLAIMS}/${SESSION}.quiet.json`)).toMatchObject({ state: 'working', ttl_seconds: 180 })
    expect(Date.parse(w.files.get(`${CLAIMS}/${SESSION}.quiet.json`)?.updated_at ?? '')).toBe(T0 + 5 * 60 * 60_000)
    await $.classic.SubagentStop({ agent_id: 'quiet', agent_type: 'general-purpose' } as never)
    expect(w.files.get(`${CLAIMS}/${SESSION}.quiet.json`)).toMatchObject({ ttl_seconds: 0, claims: [] })
  })

  test('task_claim adds ref claims and the status shows the distinct count', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(EDIT('/g/wt/repo/a/f.ts'))
    const result = await $.tool.call({ tool: TASK_CLAIM, refs: ['feature/x', ' T-9 ', '', 7] } as never)
    await w.clock.settle()
    expect(JSON.stringify(result)).toContain('feature/x')
    expect(mainDoc(w).claims.filter(c => c.kind === 'ref').map(c => c.ref)).toEqual(['feature/x', 'T-9'])
    expect(w.statuses.at(-1)).toBe('claimed: 3')
    await endTurn($, w)
    expect(w.statuses.at(-1)).toBeUndefined()
  })
})

describe('resilience', () => {
  test('a failing write never fails or slows the tool call', async ($, on) => {
    const w = world(on)
    w.failWrites()
    await startTurn($, w)
    const result = await $.tool.call(EDIT('/g/wt/repo/a/f.ts'))
    await w.clock.advance(60_000)
    expect(JSON.stringify(result)).toContain('ok')
    expect(w.writes.length).toBe(0)
  })

  test('without TOOLBELT_HOME the files go to ~/.toolbelt/claims', async ($, on) => {
    const w = world(on, { HOME: '/home/dev', GIT_PROJECTS_WORKDIR: WORK })
    await startTurn($, w)
    expect([...w.files.keys()]).toEqual([`/home/dev/.toolbelt/claims/${SESSION}.json`])
  })
})


// ---- activity: what each tool call did ----

const BASH = (command: string, delay_ms = 0, agentId?: string) => {
  if (delay_ms > 0) delays.set(command, delay_ms)
  return { tool: 'Bash', command, agentId } as never
}
const CALL = (tool: string, fields: Record<string, unknown>, delay_ms = 0) => {
  const key = String(fields['prompt'] ?? fields['pattern'] ?? '')
  if (delay_ms > 0) delays.set(key, delay_ms)
  return { tool, ...fields } as never
}

const wait = (ms: number): Promise<void> => new Promise(resolve => setTimeout(resolve, ms))

const lastChunk = (w: World): Chunk => {
  const chunk = w.chunks[w.chunks.length - 1]
  if (chunk === undefined) throw new Error('no activity chunk written')
  return chunk
}

const parts = (t: NonNullable<Chunk['totals']>): number => t.tool_ms + t.delegated_ms + t.blocked_ms + t.model_ms

describe('activity', () => {
  test('a turn writes one final chunk: each call timed, with its tool, detail and worktree', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(BASH('ls src', 30))
    await $.tool.call(CALL('Read', { file_path: '/g/wt/repo/feature/src/a.ts' }))
    await $.tool.call(CALL('mcp__x__thing', {}))
    await endTurn($, w)

    expect(w.chunks).toHaveLength(1)
    const chunk = lastChunk(w)
    expect(chunk).toMatchObject({ version: 1, holder: SESSION, agent_id: null, turn_id: 't1', seq: 0, final: true })
    expect(chunk.calls.map(c => [c.tool, c.worktree, c.ok])).toEqual([
      ['Bash', null, true],
      ['Read', '/g/wt/repo/feature', true],
      ['mcp__x__thing', null, true],
    ])
    expect(chunk.calls[0]?.detail).toBe('ls src')
    expect(chunk.calls[0]?.duration_ms).toBeGreaterThanOrEqual(25)
  })

  test('reads are attributed to a worktree although they claim nothing', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(CALL('Read', { file_path: '/g/wt/repo/feature/src/a.ts' }))
    await endTurn($, w)

    expect(lastChunk(w).calls[0]?.worktree).toBe('/g/wt/repo/feature')
    expect(w.files.get(`${CLAIMS}/${SESSION}.json`)?.claims ?? []).toEqual([])
  })

  test('the shell is read through a chain: a later cd moves the rest, and an option names where a command runs', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(BASH('cd /g/toolbelt && make && cd /g/wt/repo/one && ls'))
    await $.tool.call(BASH('git -C /g/wt/repo/two status | head'))
    await $.tool.call(BASH('pnpm --dir=/g/wt/repo/three test && echo done'))
    await $.tool.call(BASH('cat /g/wt/repo/four/src/a.ts'))
    await $.tool.call(BASH('echo hi'))
    await endTurn($, w)

    expect(lastChunk(w).calls.map(c => c.worktree)).toEqual([
      '/g/wt/repo/one',
      '/g/wt/repo/two',
      '/g/wt/repo/three',
      '/g/wt/repo/four',
      // no path of its own: the one worktree the turn claimed (`git -C` claims two)
      '/g/wt/repo/two',
    ])
  })

  test('a call with no path takes the worktree the turn claimed, when there is just one', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(CALL('mcp__x__thing', {}))
    await $.tool.call(EDIT('/g/wt/repo/feature/src/a.ts'))
    await endTurn($, w)

    expect(lastChunk(w).calls.map(c => c.worktree)).toEqual(['/g/wt/repo/feature', '/g/wt/repo/feature'])
  })

  test('the parts of a turn add up to its wall time; parallel calls count once', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await wait(20)
    await Promise.all([$.tool.call(BASH('sleep 1', 60)), $.tool.call(BASH('sleep 2', 60))])
    await wait(20)
    await $.turn.complete({ answer: '', durationMs: 200, isAborted: false, turnId: 't1', reason: 'answer' } as never)
    await w.clock.settle()

    const totals = lastChunk(w).totals
    expect(totals).not.toBeNull()
    if (totals === null) return
    expect(totals.wall_ms).toBe(200)
    expect(parts(totals)).toBe(200)
    // two 60 ms calls at once: about 60 ms of tool time, not 120
    expect(totals.tool_ms).toBeGreaterThanOrEqual(55)
    expect(totals.tool_ms).toBeLessThan(110)
    expect(totals.blocked_ms).toBe(0)
  })

  test('time blocked on a permission prompt is blocked time, not tool time', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    const running = $.tool.call(BASH('rm -rf build', 120))
    await wait(20)
    await $.classic.PermissionRequest({ tool_name: 'Bash', tool_input: {}, permission_suggestions: [] } as never)
    await wait(60)
    await $.classic.PostToolUse({ tool_name: 'Bash', tool_input: {}, tool_response: {}, tool_use_id: 'u' } as never)
    await running
    await $.turn.complete({ answer: '', durationMs: 300, isAborted: false, turnId: 't1', reason: 'answer' } as never)
    await w.clock.settle()

    const chunk = lastChunk(w)
    const totals = chunk.totals
    if (totals === null) throw new Error('no totals')
    expect(totals.blocked_ms).toBeGreaterThanOrEqual(50)
    expect(chunk.calls[0]?.blocked_ms).toBeGreaterThanOrEqual(50)
    // the call's 120 ms less the blocked part
    expect(totals.tool_ms).toBeLessThan(totals.blocked_ms + 50)
    expect(parts(totals)).toBe(totals.wall_ms)
  })

  test('a subagent wait is delegated time, and its calls are its own holder\'s', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.classic.SubagentStart({ agent_id: 'ag', agent_type: 'general-purpose' } as never)
    const task = $.tool.call(CALL('Task', { prompt: 'x' }, 80))
    await $.tool.call(BASH('ls', 0, 'ag'))
    await task
    await $.classic.SubagentStop({ agent_id: 'ag', agent_type: 'general-purpose', stop_hook_active: false } as never)
    await endTurn($, w)

    const sub = w.chunks.find(c => c.agent_id === 'ag')
    const main = w.chunks.find(c => c.agent_id === null)
    expect(sub?.holder).toBe(`${SESSION}.ag`)
    expect(sub?.calls.map(c => c.tool)).toEqual(['Bash'])
    expect(main?.calls.map(c => [c.tool, c.delegated])).toEqual([['Task', true]])
    expect(main?.totals?.delegated_ms).toBeGreaterThanOrEqual(70)
    expect(main?.totals?.tool_ms).toBe(0)
  })

  test('a call the failure hook reports is not ok', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(BASH('false'))
    await $.classic.PostToolUseFailure({ tool_name: 'Bash', tool_input: {}, error: 'x', tool_use_id: 'u' } as never)
    await endTurn($, w)

    expect(lastChunk(w).calls[0]?.ok).toBe(false)
  })

  test('a call whose result is an error is not ok (refused, failed), and neither is one the user denied', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    denied.add('sleep 99')
    await $.tool.call(BASH('sleep 99')).catch(() => undefined)
    const asked = $.tool.call(BASH('rm x', 40))
    await wait(10)
    await $.classic.PermissionDenied({ tool_name: 'Bash', tool_input: {}, tool_use_id: 'u', reason: 'no' } as never)
    await asked
    await endTurn($, w)

    expect(lastChunk(w).calls.map(c => [c.detail, c.ok])).toEqual([
      ['sleep 99', false],
      ['rm x', false],
    ])
  })

  test('a call says what it is about by whatever field its tool has', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(CALL('mcp__x__js', { text: 'document.title' }))
    await $.tool.call(CALL('Task', { description: 'explore the cache', prompt: 'a long brief' }))
    await $.tool.call(CALL('WebFetch', { url: 'https://example.com/a' }))
    await endTurn($, w)

    expect(lastChunk(w).calls.map(c => c.detail)).toEqual(['document.title', 'explore the cache', 'https://example.com/a'])
  })

  test('a call still running when the turn ends is closed with it and marked unended', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    void $.tool.call(BASH('sleep 100', 5000))
    await wait(10)
    await endTurn($, w, 'aborted')

    const call = lastChunk(w).calls[0]
    expect(call?.unended).toBe(true)
    expect(call?.ok).toBeNull()
    expect(lastChunk(w).reason).toBe('aborted')
  })

  test('the claim file says what the holder is running now', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    await $.tool.call(EDIT('/g/wt/repo/feature/src/a.ts'))
    await $.tool.call(BASH('pnpm test', 0))
    w.clock.advance(30_000)
    await w.clock.settle()

    expect(mainDoc(w).activity).toMatchObject({ tool: 'Bash', detail: 'pnpm test', open: false })
  })

  test('a long turn writes its finished calls part way', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    for (let i = 0; i < 200; i++) await $.tool.call(CALL('Grep', { pattern: `p${i}` }))
    w.clock.advance(30_000)
    await w.clock.settle()

    expect(w.chunks.map(c => [c.seq, c.final, c.calls.length])).toEqual([[0, false, 200]])
    await $.tool.call(CALL('Grep', { pattern: 'last' }))
    await endTurn($, w)
    expect(w.chunks.map(c => [c.seq, c.final, c.calls.length])).toEqual([
      [0, false, 200],
      [1, true, 1],
    ])
  })

  test('a failing activity write never fails the call', async ($, on) => {
    const w = world(on)
    await startTurn($, w)
    w.failWrites()
    await $.tool.call(BASH('ls'))
    await endTurn($, w)

    expect(w.chunks).toEqual([])
  })
})
