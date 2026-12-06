/** Only for the loopback browser verification database. */
import { randomUUID } from "node:crypto";
import { hash } from "@node-rs/argon2";
import { Pool } from "pg";

const url = new URL(process.env.DATABASE_URL ?? "");
if (url.hostname !== "127.0.0.1" || url.port !== "55437" || url.pathname !== "/legible_test") {
  throw new Error("Historical source fixtures require the dedicated loopback browser database");
}
const pool = new Pool({ connectionString: url.href });
const db = await pool.connect();
const passwordHash = await hash("Disposable history fixture only 2026");
const fixtures = [
  { name: "paid", plan: "pro", status: "active", verified: true, runs: [1, 2, 3, 4] },
  { name: "downgraded", plan: "pro", status: "canceled", verified: true, runs: [5] },
  { name: "free", plan: "free", status: "inactive", verified: false, runs: [] },
];

try {
  await db.query("BEGIN");
  for (const fixture of fixtures) {
    const email = `v1-history-${fixture.name}@example.test`;
    const { rows: [user] } = await db.query(
      `INSERT INTO web.users (email, password_hash) VALUES ($1,$2)
       ON CONFLICT (email) DO UPDATE SET password_hash=excluded.password_hash RETURNING id`, [email, passwordHash],
    );
    let { rows: [workspace] } = await db.query("SELECT id FROM web.workspaces WHERE owner_id=$1", [user.id]);
    if (!workspace) {
      ({ rows: [workspace] } = await db.query(
        "INSERT INTO web.workspaces (owner_id,name) VALUES ($1,'Historical source fixture') RETURNING id", [user.id],
      ));
    }
    await db.query("DELETE FROM web.subscriptions WHERE workspace_id=$1", [workspace.id]);
    await db.query(
      `INSERT INTO web.subscriptions (workspace_id,plan,status,verified_live_billing,current_period_end)
       VALUES ($1,$2,$3,$4,now()+interval '1 day')`, [workspace.id, fixture.plan, fixture.status, fixture.verified],
    );
    for (const number of fixture.runs) {
      const run = `run_${String(number).repeat(32)}`;
      const author = number === 3 ? randomUUID() : user.id;
      const age = number === 1 ? 2 : 0;
      await db.query(
        `INSERT INTO runtime.runs (id,workspace_id,user_id,demo,status,started_at)
         VALUES ($1,$2,$3,'governed-agent','completed',now()-$4*interval '1 minute')
         ON CONFLICT (id) DO UPDATE SET workspace_id=excluded.workspace_id,user_id=excluded.user_id,started_at=excluded.started_at`,
        [run, workspace.id, author, age],
      );
      if (number !== 4) await db.query(
        `INSERT INTO runtime.run_events (run_id,seq,type,payload)
         VALUES ($1,1,'workflow.source',$2::jsonb) ON CONFLICT (run_id,seq) DO NOTHING`,
        [run, JSON.stringify({ python: `# Recorded synthetic workflow ${number}\nprint("fixture")\n` })],
      );
    }
  }
  await db.query("COMMIT");
} catch (error) {
  await db.query("ROLLBACK");
  throw error;
} finally {
  db.release();
  await pool.end();
}
