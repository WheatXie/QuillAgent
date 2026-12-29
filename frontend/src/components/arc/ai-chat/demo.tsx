"use client";

import { useEffect, useState } from "react";
import type { IconType } from "@lobehub/icons";
import Claude from "@lobehub/icons/es/Claude";
import Gemini from "@lobehub/icons/es/Gemini";
import Github from "@lobehub/icons/es/Github";
import Mistral from "@lobehub/icons/es/Mistral";
import OpenAI from "@lobehub/icons/es/OpenAI";
import AiChat from "./ai-chat";
import type {
  AiChatHistoryItem,
  AiChatMessage,
  ChatMarkProps,
  ChatModel,
  ChatRespond,
  ChatSource,
  ChatSuggestion,
  ChatTool,
} from "./ai-chat";

export const meta = "Live · block";

export default function AiChatDemo() {
  const [respond] = useState(createSampleResponder);
  const [playback] = useState(createSamplePlayback);
  useEffect(() => () => playback.dispose(), [playback]);

  return (
    <AiChat
      models={sampleModels}
      respond={respond}
      initialMessages={sampleMessages}
      history={sampleHistory}
      suggestions={sampleSuggestions}
      autoPlay={playback}
    />
  );
}

function brandMark(Icon: IconType, label: string) {
  return function Mark({ title = label, ...rest }: ChatMarkProps) {
    return <Icon role="img" aria-label={title} {...rest} />;
  };
}

const ClaudeMark = brandMark(Claude, "Claude");

function PostgresMark({ title = "PostgreSQL", ...rest }: ChatMarkProps) {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" role="img" aria-label={title} {...rest}>
      <path d="M23.5594 14.7228a.5269.5269 0 0 0-.0563-.1191c-.139-.2632-.4768-.3418-1.0074-.2321-1.6533.3411-2.2935.1312-2.5256-.0191 1.342-2.0482 2.445-4.522 3.0411-6.8297.2714-1.0507.7982-3.5237.1222-4.7316a1.5641 1.5641 0 0 0-.1509-.235C21.6931.9086 19.8007.0248 17.5099.0005c-1.4947-.0158-2.7705.3461-3.1161.4794a9.449 9.449 0 0 0-.5159-.0816 8.044 8.044 0 0 0-1.3114-.1278c-1.1822-.0184-2.2038.2642-3.0498.8406-.8573-.3211-4.7888-1.645-7.2219.0788C.9359 2.1526.3086 3.8733.4302 6.3043c.0409.818.5069 3.334 1.2423 5.7436.4598 1.5065.9387 2.7019 1.4334 3.582.553.9942 1.1259 1.5933 1.7143 1.7895.4474.1491 1.1327.1441 1.8581-.7279.8012-.9635 1.5903-1.8258 1.9446-2.2069.4351.2355.9064.3625 1.39.3772a.0569.0569 0 0 0 .0004.0041 11.0312 11.0312 0 0 0-.2472.3054c-.3389.4302-.4094.5197-1.5002.7443-.3102.064-1.1344.2339-1.1464.8115-.0025.1224.0329.2309.0919.3268.2269.4231.9216.6097 1.015.6331 1.3345.3335 2.5044.092 3.3714-.6787-.017 2.231.0775 4.4174.3454 5.0874.2212.5529.7618 1.9045 2.4692 1.9043.2505 0 .5263-.0291.8296-.0941 1.7819-.3821 2.5557-1.1696 2.855-2.9059.1503-.8707.4016-2.8753.5388-4.1012.0169-.0703.0357-.1207.057-.1362.0007-.0005.0697-.0471.4272.0307a.3673.3673 0 0 0 .0443.0068l.2539.0223.0149.001c.8468.0384 1.9114-.1426 2.5312-.4308.6438-.2988 1.8057-1.0323 1.5951-1.6698zM2.371 11.8765c-.7435-2.4358-1.1779-4.8851-1.2123-5.5719-.1086-2.1714.4171-3.6829 1.5623-4.4927 1.8367-1.2986 4.8398-.5408 6.108-.13-.0032.0032-.0066.0061-.0098.0094-2.0238 2.044-1.9758 5.536-1.9708 5.7495-.0002.0823.0066.1989.0162.3593.0348.5873.0996 1.6804-.0735 2.9184-.1609 1.1504.1937 2.2764.9728 3.0892.0806.0841.1648.1631.2518.2374-.3468.3714-1.1004 1.1926-1.9025 2.1576-.5677.6825-.9597.5517-1.0886.5087-.3919-.1307-.813-.5871-1.2381-1.3223-.4796-.839-.9635-2.0317-1.4155-3.5126zm6.0072 5.0871c-.1711-.0428-.3271-.1132-.4322-.1772.0889-.0394.2374-.0902.4833-.1409 1.2833-.2641 1.4815-.4506 1.9143-1.0002.0992-.126.2116-.2687.3673-.4426a.3549.3549 0 0 0 .0737-.1298c.1708-.1513.2724-.1099.4369-.0417.156.0646.3078.26.3695.4752.0291.1016.0619.2945-.0452.4444-.9043 1.2658-2.2216 1.2494-3.1676 1.0128zm2.094-3.988-.0525.141c-.133.3566-.2567.6881-.3334 1.003-.6674-.0021-1.3168-.2872-1.8105-.8024-.6279-.6551-.9131-1.5664-.7825-2.5004.1828-1.3079.1153-2.4468.079-3.0586-.005-.0857-.0095-.1607-.0122-.2199.2957-.2621 1.6659-.9962 2.6429-.7724.4459.1022.7176.4057.8305.928.5846 2.7038.0774 3.8307-.3302 4.7363-.084.1866-.1633.3629-.2311.5454zm7.3637 4.5725c-.0169.1768-.0358.376-.0618.5959l-.146.4383a.3547.3547 0 0 0-.0182.1077c-.0059.4747-.054.6489-.115.8693-.0634.2292-.1353.4891-.1794 1.0575-.11 1.4143-.8782 2.2267-2.4172 2.5565-1.5155.3251-1.7843-.4968-2.0212-1.2217a6.5824 6.5824 0 0 0-.0769-.2266c-.2154-.5858-.1911-1.4119-.1574-2.5551.0165-.5612-.0249-1.9013-.3302-2.6462.0044-.2932.0106-.5909.019-.8918a.3529.3529 0 0 0-.0153-.1126 1.4927 1.4927 0 0 0-.0439-.208c-.1226-.4283-.4213-.7866-.7797-.9351-.1424-.059-.4038-.1672-.7178-.0869.067-.276.1831-.5875.309-.9249l.0529-.142c.0595-.16.134-.3257.213-.5012.4265-.9476 1.0106-2.2453.3766-5.1772-.2374-1.0981-1.0304-1.6343-2.2324-1.5098-.7207.0746-1.3799.3654-1.7088.5321a5.6716 5.6716 0 0 0-.1958.1041c.0918-1.1064.4386-3.1741 1.7357-4.4823a4.0306 4.0306 0 0 1 .3033-.276.3532.3532 0 0 0 .1447-.0644c.7524-.5706 1.6945-.8506 2.802-.8325.4091.0067.8017.0339 1.1742.081 1.939.3544 3.2439 1.4468 4.0359 2.3827.8143.9623 1.2552 1.9315 1.4312 2.4543-1.3232-.1346-2.2234.1268-2.6797.779-.9926 1.4189.543 4.1729 1.2811 5.4964.1353.2426.2522.4522.2889.5413.2403.5825.5515.9713.7787 1.2552.0696.087.1372.1714.1885.245-.4008.1155-1.1208.3825-1.0552 1.717-.0123.1563-.0423.4469-.0834.8148-.0461.2077-.0702.4603-.0994.7662zm.8905-1.6211c-.0405-.8316.2691-.9185.5967-1.0105a2.8566 2.8566 0 0 0 .135-.0406 1.202 1.202 0 0 0 .1342.103c.5703.3765 1.5823.4213 3.0068.1344-.2016.1769-.5189.3994-.9533.6011-.4098.1903-1.0957.333-1.7473.3636-.7197.0336-1.0859-.0807-1.1721-.151zm.5695-9.2712c-.0059.3508-.0542.6692-.1054 1.0017-.055.3576-.112.7274-.1264 1.1762-.0142.4368.0404.8909.0932 1.3301.1066.887.216 1.8003-.2075 2.7014a3.5272 3.5272 0 0 1-.1876-.3856c-.0527-.1276-.1669-.3326-.3251-.6162-.6156-1.1041-2.0574-3.6896-1.3193-4.7446.3795-.5427 1.3408-.5661 2.1781-.463zm.2284 7.0137a12.3762 12.3762 0 0 0-.0853-.1074l-.0355-.0444c.7262-1.1995.5842-2.3862.4578-3.4385-.0519-.4318-.1009-.8396-.0885-1.2226.0129-.4061.0666-.7543.1185-1.0911.0639-.415.1288-.8443.1109-1.3505.0134-.0531.0188-.1158.0118-.1902-.0457-.4855-.5999-1.938-1.7294-3.253-.6076-.7073-1.4896-1.4972-2.6889-2.0395.5251-.1066 1.2328-.2035 2.0244-.1859 2.0515.0456 3.6746.8135 4.8242 2.2824a.908.908 0 0 1 .0667.1002c.7231 1.3556-.2762 6.2751-2.9867 10.5405zm-8.8166-6.1162c-.025.1794-.3089.4225-.6211.4225a.5821.5821 0 0 1-.0809-.0056c-.1873-.026-.3765-.144-.5059-.3156-.0458-.0605-.1203-.178-.1055-.2844.0055-.0401.0261-.0985.0925-.1488.1182-.0894.3518-.1226.6096-.0867.3163.0441.6426.1938.6113.4186zm7.9305-.4114c.0111.0792-.049.201-.1531.3102-.0683.0717-.212.1961-.4079.2232a.5456.5456 0 0 1-.075.0052c-.2935 0-.5414-.2344-.5607-.3717-.024-.1765.2641-.3106.5611-.352.297-.0414.6111.0088.6356.1851z" />
    </svg>
  );
}

/** Models the sample header menu offers, with the mark each one is drawn with. */
const sampleModels: ChatModel[] = [
  {
    id: "claude-opus-5-5",
    name: "Claude Opus 5.5",
    note: "Anthropic",
    mark: ClaudeMark,
    color: "#D97757",
  },
  {
    id: "claude-sonnet-5-5",
    name: "Claude Sonnet 5.5",
    note: "Anthropic",
    mark: ClaudeMark,
    color: "#D97757",
  },
  { id: "gpt-6-1-sol", name: "GPT-6.1 Sol", note: "OpenAI", mark: brandMark(OpenAI, "OpenAI") },
  {
    id: "gemini-4-argon",
    name: "Gemini 4 Argon",
    note: "Google",
    mark: brandMark(Gemini.Color, "Gemini"),
  },
  {
    id: "mistral-large-4",
    name: "Mistral Large 4",
    note: "Mistral AI",
    mark: brandMark(Mistral.Color, "Mistral AI"),
  },
];

const postgres = { mark: PostgresMark, color: "#4169E1" };

const sourceAlterTable: ChatSource = {
  ...postgres,
  title: "PostgreSQL 17: ALTER TABLE",
  url: "https://www.postgresql.org/docs/17/sql-altertable.html",
  snippet:
    "Validating a constraint takes only a SHARE UPDATE EXCLUSIVE lock, and SET NOT NULL skips the table scan when a valid CHECK constraint already proves no NULL can exist.",
};

const sourceLocking: ChatSource = {
  ...postgres,
  title: "PostgreSQL 17: Explicit locking",
  url: "https://www.postgresql.org/docs/17/explicit-locking.html",
  snippet:
    "SHARE UPDATE EXCLUSIVE protects a table against concurrent schema changes and VACUUM runs. It does not conflict with the ROW EXCLUSIVE lock that writes take.",
};

const sourceClientConfig: ChatSource = {
  ...postgres,
  title: "PostgreSQL 17: Client connection defaults",
  url: "https://www.postgresql.org/docs/17/runtime-config-client.html",
  snippet:
    "lock_timeout aborts any statement that waits longer than the given time while trying to acquire a lock.",
};

const sourceCreateIndex: ChatSource = {
  ...postgres,
  title: "PostgreSQL 17: CREATE INDEX",
  url: "https://www.postgresql.org/docs/17/sql-createindex.html",
  snippet:
    "With CONCURRENTLY, PostgreSQL builds the index without taking any locks that prevent concurrent inserts, updates or deletes on the table.",
};

const sourceStrongMigrations: ChatSource = {
  mark: brandMark(Github, "GitHub"),
  title: "strong_migrations: Setting NOT NULL on an existing column",
  url: "https://github.com/ankane/strong_migrations",
  snippet:
    "Add a check constraint without validating existing rows, validate it in a separate step, then set NOT NULL.",
};

interface SampleScenario {
  id: string;
  match: RegExp;
  title: string;
  reasoning: string;
  seconds: number;
  tool?: ChatTool;
  sources?: ChatSource[];
  text: string;
  /** First line swapped in when the same prompt is retried. */
  retryLead?: string;
  /** Message the first run fails with, so Retry has something to recover from. */
  failFirst?: string;
}

const sampleEstimate: SampleScenario = {
  id: "estimate",
  match: /how long|estimate|backfill take|per batch|duration/i,
  title: "Backfill estimate",
  reasoning:
    "Use the real row count rather than the planner estimate, then multiply the batch count by a realistic time per batch, including a pause for the replicas.",
  seconds: 2,
  tool: {
    id: "count",
    name: "Queried orders",
    activeName: "Querying orders",
    status: "done",
    summary: "40,213,880 rows",
    icon: "database",
    ...postgres,
    input: ["SELECT count(*) FROM orders;"],
    output: "40,213,880",
  },
  text: `About 23 minutes. The table has 40,213,880 rows, so 5,000 rows per batch makes 8,043 batches.

- **Per batch:** about 120 ms for the update and a 50 ms pause so replicas keep up
- **Total:** 8,043 \xd7 170 ms ≈ 1,367 s, or just under 23 minutes
- **Lag:** if replication lag passes 5 s, double the pause instead of shrinking the batch

Walk the primary key in ranges, so every batch uses the index and never rescans finished rows:

\`\`\`sql
UPDATE orders o
SET region = c.region
FROM customers c
WHERE c.id = o.customer_id
  AND o.id >= $1 AND o.id < $1 + 5000
  AND o.region IS NULL;
\`\`\``,
  retryLead: "Just under 23 minutes, at about 170 ms for each of the 8,043 batches.",
};

const sampleLag: SampleScenario = {
  id: "lag",
  match: /\blag\b|replica/i,
  title: "Replication lag",
  reasoning:
    "Read the replay delay on the replica itself, then compare it with the threshold the backfill should pause at.",
  seconds: 2,
  tool: {
    id: "lag",
    name: "Queried replica-eu-2",
    activeName: "Querying replica-eu-2",
    status: "done",
    summary: "0.4 s behind",
    icon: "database",
    ...postgres,
    input: ["SELECT now() - pg_last_xact_replay_timestamp() AS lag;"],
    output: "00:00:00.412",
  },
  failFirst: "Could not reach replica-eu-2. The connection timed out after 10 seconds.",
  text: `replica-eu-2 is **0.4 seconds** behind the primary, well inside a safe range for a batched backfill.

- **Replay lag:** 0.4 s
- **Received but not replayed:** 2.1 MB of WAL
- **Rule of thumb:** pause the backfill when lag passes 5 s, and resume once it drops under 1 s`,
};

const sampleVerify: SampleScenario = {
  id: "verify",
  match: /$^/,
  title: "",
  reasoning:
    "This preview only knows the orders migration, so answer with the step that usually comes next: checking the backfill before release.",
  seconds: 1,
  text: "In this preview I only know the `orders` migration, so here is the step that usually comes next: check the backfill before you ship.\n\n```sql\nSELECT count(*) FROM orders WHERE region IS NULL;\n\nSELECT conname, convalidated FROM pg_constraint\nWHERE conrelid = 'orders'::regclass;\n```\n\nYou want zero rows without a region, and `convalidated` set to true for the check.",
};

const sampleScenarios: SampleScenario[] = [
  sampleLag,
  {
    id: "rollback",
    match: /roll ?back|undo|revert/i,
    title: "Rollback plan",
    reasoning:
      "Each step is reversible on its own, and the column can stay until the app stops reading it.",
    seconds: 2,
    text: "Each step can be undone on its own, and none of them loses data.\n\n1. **Before `SET NOT NULL`:** drop the check constraint. Writes never noticed it.\n2. **After `SET NOT NULL`:** run `ALTER COLUMN region DROP NOT NULL`, which is instant.\n3. **The column itself:** leave it in place until the app stops reading it, then drop it in a later release.\n\nKeep `region IS NULL` in the backfill's `WHERE` clause, so a rerun after a rollback only touches the rows it missed.",
    retryLead:
      "Every step is reversible, and you can undo them in reverse order without losing data.",
  },
  {
    id: "index",
    match: /index/i,
    title: "Index on region",
    reasoning:
      "A plain CREATE INDEX blocks writes for the whole build. CONCURRENTLY avoids that at the cost of a slower build.",
    seconds: 3,
    tool: {
      id: "search-index",
      name: "Searched the web",
      activeName: "Searching the web",
      status: "done",
      summary: "1 source",
      icon: "search",
      input: ["postgres 17 create index concurrently"],
    },
    sources: [sourceCreateIndex],
    text: "Build it with `CREATE INDEX CONCURRENTLY`, so writes keep flowing while it builds. [1]\n\n```sql\nCREATE INDEX CONCURRENTLY orders_region_idx ON orders (region);\n```\n\nIt takes longer than a normal build and cannot run inside a transaction block. If it fails, it leaves an invalid index behind: drop it and run the build again.",
  },
  sampleEstimate,
  {
    id: "add-column",
    match:
      /not null|non-null|nonnull|add (a |the )?(\w+ )?column|without (blocking|downtime|locking)/i,
    title: "Add region to orders",
    reasoning:
      "A NOT NULL column with no default fails on existing rows, and setting it on a filled column scans 40M rows under an exclusive lock. Safer path: nullable column, batched backfill, a NOT VALID check, validation under a weaker lock, then SET NOT NULL, which can skip the scan. Confirm the lock levels in the docs.",
    seconds: 4,
    tool: {
      id: "search",
      name: "Searched the web",
      activeName: "Searching the web",
      status: "done",
      summary: "4 sources",
      icon: "search",
      input: ["postgres 17 set not null without table scan", "validate constraint lock level"],
    },
    sources: [sourceAlterTable, sourceLocking, sourceStrongMigrations, sourceClientConfig],
    text: "Split it into four short steps, so no single statement holds a heavy lock for long.\n\n1. **Add the column as nullable.** With no default, this only touches the catalog and returns at once.\n2. **Backfill in batches** of about 5,000 rows, committing each batch so transactions stay short and autovacuum keeps up.\n3. **Add a `NOT VALID` check, then validate it.** Validation scans the table under a `SHARE UPDATE EXCLUSIVE` lock, so reads and writes keep flowing. [1][2]\n4. **Set `NOT NULL`.** Postgres sees the validated check and skips the full scan, so this lock lasts milliseconds. [1][3]\n\n```sql\nALTER TABLE orders ADD COLUMN region text;\n\nALTER TABLE orders ADD CONSTRAINT orders_region_not_null\n  CHECK (region IS NOT NULL) NOT VALID;\n\nALTER TABLE orders VALIDATE CONSTRAINT orders_region_not_null;\nALTER TABLE orders ALTER COLUMN region SET NOT NULL;\nALTER TABLE orders DROP CONSTRAINT orders_region_not_null;\n```\n\nRun each `ALTER` with a short `lock_timeout`, such as `2s`, so a statement stuck behind a long query gives up instead of queueing every write behind it. [4]",
    retryLead: "Do it in four steps, each holding a heavy lock for only a moment.",
  },
];

const pickScenario = (prompt: string) =>
  sampleScenarios.find((scenario) => scenario.match.test(prompt)) ?? sampleVerify;

/** Prompts the empty state offers before the first message. */
const sampleSuggestions: ChatSuggestion[] = [
  {
    label: "Add a NOT NULL column without downtime",
    prompt: "How do I add a NOT NULL column to a 40M row table without blocking writes?",
    icon: "database",
  },
  {
    label: "Estimate a backfill for 40M rows",
    prompt: "How long will a backfill of 40M rows take at 5,000 rows per batch?",
    icon: "timer",
  },
  { label: "Check replication lag on replica-eu-2", icon: "activity" },
];

/** Conversations the sample title menu lists. */
const sampleHistory: AiChatHistoryItem[] = [
  {
    id: "partition-events",
    title: "Partition the events table",
    group: "今天",
    messages: [
      {
        role: "user",
        content:
          "Should we partition `events` by month or by week? It grows by about 90M rows a month.",
      },
      {
        role: "assistant",
        model: "claude-opus-5-5",
        thoughtFor: 3,
        reasoning:
          "At 90M rows a month the main costs are vacuum time and retention deletes. Monthly partitions keep both cheap without a large partition count.",
        content:
          "By month. At about 90M rows a month, each partition stays small enough for quick vacuums and index builds, and the partition count stays low.\n\n- **Retention:** dropping a month is one `DETACH PARTITION` and a `DROP TABLE`, with no bulk delete\n- **Queries:** filters on `created_at` prune to one or two partitions\n- **Weekly** partitions only pay off once a single month gets slow to vacuum",
      },
    ],
  },
  {
    id: "status-page",
    title: "Status page incident draft",
    group: "更早",
    messages: [
      {
        role: "user",
        content:
          "Draft a status page update for the checkout slowdown on October 14. It was resolved at 15:40 UTC.",
      },
      {
        role: "assistant",
        model: "claude-sonnet-5-5",
        thoughtFor: 2,
        reasoning:
          "Lead with the impact and the time window, say plainly that no payment was lost, then the cause and the fix.",
        content: `**Resolved: slower checkout**

Between 14:55 and 15:40 UTC on October 14, some customers saw checkout take longer than usual. No payment was lost or charged twice. A database migration held a lock for longer than expected; we stopped it, and checkout recovered at 15:40 UTC.

We are adding lock timeouts to every migration, so a schema change cannot hold up checkout again.`,
      },
    ],
  },
  {
    id: "churn-themes",
    title: "Churn interview themes",
    group: "更早",
    messages: [
      {
        role: "user",
        content: "Summarize the themes from the 12 churn interviews in three bullets.",
      },
      {
        role: "assistant",
        model: "gpt-6-1-sol",
        thoughtFor: 5,
        reasoning:
          "Group the notes by the reason each customer gave first, then count how many interviews mention each.",
        content: `- **Setup took too long:** 7 of 12 never finished connecting their data in the first week
- **Pricing jumped at 10 seats:** 4 left at renewal when the team plan started
- **Exports were missing:** 3 needed CSV exports for finance and moved to a tool that had them`,
      },
    ],
  },
];

const sleep = (ms: number, signal: AbortSignal) =>
  new Promise<void>((resolve) => {
    if (signal.aborted) return resolve();
    const timer = setTimeout(done, ms);
    function done() {
      clearTimeout(timer);
      signal.removeEventListener("abort", done);
      resolve();
    }
    signal.addEventListener("abort", done, { once: true });
  });

/** Greedy word-safe chunker, so a paced reveal never cuts a word in half. */
function chunkText(text: string, size: number): string[] {
  const out: string[] = [];
  let index = 0;
  while (index < text.length) {
    let end = Math.min(text.length, index + size);
    const space = text.indexOf(" ", end);
    end = space === -1 || space - end > 12 ? end : space + 1;
    out.push(text.slice(index, end));
    index = end;
  }
  return out;
}

/* -------------------------------------------------------- sample responder */

/** Scripted responder with independent retry counts for each preview. */
function createSampleResponder(): ChatRespond {
  const runs = new Map<string, number>();

  return async function* respond(messages, { signal }) {
    const prompt =
      [...messages].reverse().find((message) => message.role === "user")?.content ?? "";
    const scenario = pickScenario(prompt);
    const run = runs.get(scenario.id) ?? 0;
    runs.set(scenario.id, run + 1);

    for (const chunk of chunkText(scenario.reasoning, 34)) {
      await sleep(110, signal);
      if (signal.aborted) return;
      yield { type: "reasoning", delta: chunk };
    }

    yield { type: "reasoning-end", seconds: scenario.seconds };

    if (scenario.tool) {
      yield {
        type: "tool",
        tool: {
          ...scenario.tool,
          status: "running",
          summary: undefined,
          output: undefined,
        },
      };
      await sleep(scenario.failFirst && run === 0 ? 1400 : 850, signal);
      if (signal.aborted) return;

      if (scenario.failFirst && run === 0) {
        yield {
          type: "tool",
          tool: {
            ...scenario.tool,
            status: "error",
            name: scenario.tool.activeName ?? scenario.tool.name,
            summary: "Timed out",
            output: undefined,
          },
        };
        yield { type: "error", message: scenario.failFirst };
        return;
      }

      yield {
        type: "tool",
        tool: { ...scenario.tool, sources: scenario.sources },
      };
    }

    if (scenario.sources) yield { type: "sources", sources: scenario.sources };

    const text =
      run > 0 && scenario.retryLead
        ? scenario.text.replace(/^[^\n]+/, scenario.retryLead)
        : scenario.text;

    await sleep(120, signal);
    for (const chunk of chunkText(text, 42)) {
      if (signal.aborted) return;
      yield { type: "text", delta: chunk };
      await sleep(18, signal);
    }
  };
}

const DEMO_PROMPT =
  "We need a non-null `region` column on our 40M row `orders` table in Postgres 17. How do we add it without blocking writes?";

const sampleMessages: AiChatMessage[] = [{ role: "user", content: DEMO_PROMPT }];

function createSamplePlayback() {
  let cancelled = false;
  let timer: number | undefined;
  return {
    titleForPrompt: (prompt: string) => pickScenario(prompt).title,
    afterReply(send: (prompt: string) => void) {
      if (cancelled || timer !== undefined) return;
      timer = window.setTimeout(() => {
        send("How long will the backfill take at 5,000 rows per batch?");
      }, 1500);
    },
    stop() {
      cancelled = true;
      window.clearTimeout(timer);
    },
    dispose() {
      window.clearTimeout(timer);
    },
  };
}
