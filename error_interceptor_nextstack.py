"""
error_interceptor_nextstack.py — Error patterns for the unified Next.js + Neon +
Drizzle + Vercel stack. MERGE these into error_interceptor.PATTERNS (append to the
list). They feed diagnostician.normalize() as curated `fix_hint`s, so the first
authored fix is seeded with stack-specific guidance instead of starting cold.

Two special stacks carry escalate-don't-fix semantics:
  • stack="deploy"  — external, can cost/expose. The hint tells the diagnostician
                      (and the human) to surface, never silently auto-retry.
  • stack="payment" — assist-only, certify_required. The hint says: do NOT
                      auto-fix money/card code; hand off to the human for review.

The diagnostician already escalates when a fix can't be sandbox-verified; for
deploy/payment we additionally key off these stacks so the pipeline routes them
to human confirmation rather than the auto-fix loop.
"""

NEXTSTACK_PATTERNS = [

    # ── Next.js App Router: server/client component boundary (the #1 new error) ─
    {
        "stack": "nextjs",
        "severity": "fatal",
        "regex": r"You're importing a component that needs (useState|useEffect|useReducer|useContext|use\w+)\b",
        "message": "Next.js: client hook '{1}' used in a Server Component",
        "file_regex": r"([^\s]+\.(?:tsx|jsx))",
        "fix_hint": "Add the directive 'use client' as the FIRST line of {file} (above all imports), OR move the interactive part into a separate Client Component and import it. Server Components cannot use hooks like {1}.",
    },
    {
        "stack": "nextjs",
        "severity": "fatal",
        "regex": r"(useState|useEffect|useRef|useContext) is not a function|Hooks can only be called inside",
        "message": "Next.js: React hook called outside a Client Component",
        "file_regex": r"([^\s]+\.(?:tsx|jsx))",
        "fix_hint": "The file using this hook needs 'use client' at the top. Only Client Components may call React hooks; Server Components (the default in App Router) cannot.",
    },
    {
        "stack": "nextjs",
        "severity": "fatal",
        "regex": r"Error: Event handlers cannot be passed to Client Component props|onClick.*cannot be passed",
        "message": "Next.js: event handler passed from a Server Component",
        "file_regex": r"([^\s]+\.(?:tsx|jsx))",
        "fix_hint": "An onClick/onChange is defined in a Server Component. Mark the component 'use client', or pass a Server Action instead of a function prop.",
    },
    {
        "stack": "nextjs",
        "severity": "fatal",
        "regex": r"Text content does not match server-rendered HTML|Hydration failed because",
        "message": "Next.js: hydration mismatch (server vs client render differ)",
        "file_regex": r"([^\s]+\.(?:tsx|jsx))",
        "fix_hint": "Server and client rendered different output. Common causes: using Date.now()/Math.random()/window during render, or browser-only APIs in a component without a client-side guard. Move such values into useEffect or a Client Component.",
    },

    # ── Next.js env vars: build vs runtime, public vs secret ───────────────────
    {
        "stack": "nextjs",
        "severity": "fatal",
        "regex": r"(process\.env\.\w+ is undefined|Environment variable \"?(\w+)\"? is (?:not defined|undefined|missing))",
        "message": "Next.js: environment variable missing or wrong scope",
        "file_regex": r"([^\s]+\.(?:ts|tsx|js|jsx))",
        "fix_hint": "Client-exposed vars MUST be prefixed NEXT_PUBLIC_ and are inlined at build time. Server-only secrets (DB URL, API keys) have NO prefix and may only be read in server code (route handlers, server components, server actions) — never in 'use client' files. Add the var to .env and Vercel project env, and read it on the correct side.",
    },

    # ── Drizzle ORM ────────────────────────────────────────────────────────────
    {
        "stack": "drizzle",
        "severity": "fatal",
        "regex": r"(No migrations folder found|Can't find meta/_journal\.json|drizzle-kit.*not found)",
        "message": "Drizzle: migrations not generated",
        "file_regex": r"([^\s]+\.(?:ts|js))",
        "fix_hint": "Run `drizzle-kit generate` to create migrations from schema.ts, then apply them (drizzle-kit push for dev, or migrate() at startup). Ensure drizzle.config.ts points at the schema file and the Neon connection string.",
    },
    {
        "stack": "drizzle",
        "severity": "fatal",
        "regex": r"(column .* does not exist|relation \"?\w+\"? does not exist|table .* does not exist)",
        "message": "Drizzle/Postgres: schema drift — {1}",
        "file_regex": r"([^\s]+\.(?:ts|js))",
        "fix_hint": "The DB schema is out of sync with schema.ts. Regenerate and push migrations (drizzle-kit generate && drizzle-kit push). Never hand-edit the DB; change schema.ts and migrate. Confirm the table/column name matches the Drizzle schema exactly.",
    },
    {
        "stack": "drizzle",
        "severity": "fatal",
        "regex": r"(Cannot read propert.* of undefined.*drizzle|db\.\w+ is not a function)",
        "message": "Drizzle: query builder used incorrectly",
        "file_regex": r"([^\s]+\.(?:ts|tsx|js))",
        "fix_hint": "Check the drizzle() client is initialized with the Neon connection and the schema object, and that the table is imported from schema.ts. Server-side only — never import the db client into a 'use client' file.",
    },

    # ── Neon (serverless Postgres) connection ──────────────────────────────────
    {
        "stack": "neon",
        "severity": "fatal",
        "regex": r"(connection terminated|ECONNREFUSED.*5432|SSL.*required|no pg_hba\.conf entry|password authentication failed)",
        "message": "Neon: database connection failure",
        "file_regex": None,
        "fix_hint": "Neon requires SSL and (for serverless/Vercel) the POOLED connection string. Use the @neondatabase/serverless driver with the pooled URL ending in '-pooler', include '?sslmode=require'. Verify DATABASE_URL is set in both .env (local) and Vercel project env (deploy). Never log or commit the connection string.",
    },

    # ── Vercel build / deploy (escalate — do NOT silently auto-retry) ──────────
    {
        "stack": "deploy",
        "severity": "fatal",
        "regex": r"(Build failed|Command \"?(?:next build|npm run build)\"? exited with|Module not found: Can't resolve)",
        "message": "Vercel build failed",
        "file_regex": r"([^\s]+\.(?:ts|tsx|js|jsx))",
        "fix_hint": "BUILD-TIME failure (Linux, case-sensitive). Check: import path casing matches file names exactly; runtime deps are in `dependencies` not `devDependencies`; no server-only import leaked into a client bundle. NOTE: this is a deploy-class error — fix the code locally and rebuild; do not retry the live deploy until `next build` passes locally.",
    },
    {
        "stack": "deploy",
        "severity": "fatal",
        "regex": r"(Error: No Output Directory|DEPLOYMENT_NOT_FOUND|Vercel CLI.*error|missing required environment variable)",
        "message": "Vercel deployment configuration error",
        "file_regex": None,
        "fix_hint": "ESCALATE TO HUMAN — do not auto-fix or auto-retry a deploy. Surface the exact missing config (output dir, env var, or token) and let the human set it in the Vercel dashboard. Verify no secret is being committed or logged. Deploy is a gated action requiring explicit human confirmation.",
    },

    # ── Payment (assist-only — NEVER auto-fix money/card code) ─────────────────
    {
        "stack": "payment",
        "severity": "fatal",
        "regex": r"(stripe|StripeError|No such (?:price|customer|payment_intent)|webhook signature verification failed)",
        "message": "Payment integration error (Stripe)",
        "file_regex": r"([^\s]+\.(?:ts|tsx|js))",
        "fix_hint": "ASSIST-ONLY — do NOT auto-fix payment code. Surface to the human: point to the exact file and Stripe doc, confirm test-mode keys (sk_test_/pk_test_) are in use, verify the webhook secret is set and signature verification is intact. Money-handling code must be human-reviewed before going live; never certify it as production-safe automatically.",
    },
]