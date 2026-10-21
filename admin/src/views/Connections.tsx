// Phase 9.6 — the Connections section of the Config tab.
//
// Everything this bot reaches outside itself, with its state, plus "Add
// connection". Cards are built from the LOCAL config (so an unsaved addition
// shows up at once) and annotated with the server's computed status
// (`GET /connections`) where one exists.
//
// Two kinds of change, and the panel says so plainly:
//   * a KEY (API key, webhook URL, topic) is written straight to Vault the
//     moment you press Save key — write-only, never shown again;
//   * the CONNECTION itself is config, so it goes live with Save draft +
//     ▶ Deploy Agent, like every other edit on this tab.

import { useEffect, useState } from "preact/hooks";

import {
  ApiError,
  Connection,
  getConnections,
  putSecret,
  TenantConfig,
} from "../api";
import { CheckboxField, NumberField, TextAreaField, TextField } from "./fields";

interface BookingValue {
  provider: string;
  event_type_id: number | null;
  [key: string]: unknown;
}

interface NotificationsValue {
  provider: string;
  from_number: string | null;
  [key: string]: unknown;
}

interface EmergencyValue {
  alert_channels?: string[];
  [key: string]: unknown;
}

interface McpServerValue {
  name: string;
  enabled: boolean;
  transport: string;
  url: string | null;
  headers: Record<string, string>;
  tool_allowlist: string[];
  auth_secret_ref: string | null;
  [key: string]: unknown;
}

interface RestParamValue {
  name: string;
  type: "string" | "number" | "integer" | "boolean";
  location: "path" | "query" | "body";
  required: boolean;
  description: string;
}

interface RestToolValue {
  name: string;
  description: string;
  enabled: boolean;
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  url: string;
  headers: Record<string, string>;
  auth_secret_ref: string | null;
  params: RestParamValue[];
  timeout_seconds?: number;
}

type AddKind = "" | "calendar" | "slack" | "ntfy" | "sms" | "mcp" | "rest";

const ADD_OPTIONS: { value: AddKind; label: string; hint: string }[] = [
  { value: "calendar", label: "Calendar (Cal.com)", hint: "Real availability and bookings" },
  { value: "slack", label: "Staff alerts — Slack", hint: "Escalations post to a channel" },
  { value: "ntfy", label: "Staff alerts — ntfy push", hint: "Escalations push to phones" },
  { value: "sms", label: "SMS (Twilio)", hint: "Booking texts and SMS alerts" },
  { value: "mcp", label: "MCP server", hint: "Any service with an MCP endpoint" },
  { value: "rest", label: "REST API tool", hint: "Call any HTTP API as a tool" },
];

const TOOL_NAME_RE = /^[a-z][a-z0-9_]{1,40}$/;
const MCP_NAME_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;

function secretNameFor(prefix: string, name: string): string {
  return `${prefix}_${name.toUpperCase().replace(/[^A-Z0-9]+/g, "_")}_KEY`.slice(0, 64);
}

export function ConnectionsSection({
  tenantId,
  config,
  onPatch,
  isOperator,
  reloadToken,
}: {
  tenantId: string;
  config: TenantConfig;
  onPatch: (patch: Partial<TenantConfig>) => void;
  isOperator: boolean;
  /** Changes after every save, so statuses are re-read against the new draft. */
  reloadToken: number;
}) {
  const [server, setServer] = useState<Connection[] | null>(null);
  const [platform, setPlatform] = useState<string[]>([]);
  const [adding, setAdding] = useState<AddKind>("");
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  //: The in-page "are you sure?" dialog. Every removal goes through `ask`.
  const [pending, setPending] = useState<PendingConfirm | null>(null);

  function ask(question: string, consequence: string, confirmLabel: string, run: () => void): void {
    setPending({ question, consequence, confirmLabel, run });
  }

  function reload(): void {
    getConnections(tenantId)
      .then((r) => {
        setServer(r.connections);
        setPlatform(r.platform);
      })
      .catch(() => setServer([]));
  }
  useEffect(reload, [tenantId, reloadToken]);

  const booking = config.booking as unknown as BookingValue;
  const notifications = config.notifications as unknown as NotificationsValue;
  const emergency = config.emergency as unknown as EmergencyValue;
  const alertChannels = emergency.alert_channels ?? ["sms"];
  const mcpServers = (config.mcp_servers as McpServerValue[]) ?? [];
  const restTools = (config.rest_tools as RestToolValue[]) ?? [];
  const byId = new Map((server ?? []).map((c) => [c.id, c]));

  async function storeSecret(name: string, value: string): Promise<boolean> {
    setError(null);
    try {
      await putSecret(tenantId, name, value);
      return true;
    } catch (err) {
      setError(err instanceof ApiError ? `Couldn't store the key: ${err.message}` : "Couldn't store the key.");
      return false;
    }
  }

  function done(message: string): void {
    setAdding("");
    setNotice(message);
    reload();
  }

  const SAVE_HINT = "Now press Save draft, then ▶ Deploy Agent, to switch it on.";

  // --- removals -------------------------------------------------------------
  // Every removal asks first, in-page (`ConfirmDialog`), and only edits the
  // draft — nothing changes for the live bot until save + deploy.
  function disconnectCalendar(): void {
    ask(
      "Disconnect the calendar?",
      "The bot will stop offering and booking times, and will take booking requests for staff instead.",
      "Disconnect",
      () => {
        onPatch({ booking: { ...booking, provider: "none", event_type_id: null } });
        setNotice(`Calendar disconnected in the draft. ${SAVE_HINT}`);
      },
    );
  }

  function removeAlert(channel: string): void {
    const name = channel === "slack" ? "Slack" : channel === "ntfy" ? "ntfy push" : "SMS";
    ask(
      `Remove ${name} staff alerts?`,
      `Escalations will no longer reach staff through ${name}.`,
      "Remove",
      () => {
        onPatch({ emergency: { ...emergency, alert_channels: alertChannels.filter((c) => c !== channel) } });
        setNotice(`Alert channel removed in the draft. ${SAVE_HINT}`);
      },
    );
  }

  function removeSms(): void {
    ask(
      "Disconnect Twilio SMS?",
      "Booking texts and SMS staff alerts will stop. The stored Twilio details stay in the vault.",
      "Disconnect",
      () => {
        onPatch({ notifications: { ...notifications, provider: "stub" } });
        setNotice(`SMS disconnected in the draft. ${SAVE_HINT}`);
      },
    );
  }

  function removeMcp(name: string): void {
    ask(`Remove the MCP server "${name}"?`, "The bot will lose every tool it offers.", "Remove", () => {
      onPatch({ mcp_servers: mcpServers.filter((s) => s.name !== name) });
      setNotice(`MCP server removed in the draft. ${SAVE_HINT}`);
    });
  }

  function toggleMcp(name: string, enabled: boolean): void {
    onPatch({ mcp_servers: mcpServers.map((s) => (s.name === name ? { ...s, enabled } : s)) });
  }

  function removeRest(name: string): void {
    ask(`Remove the REST API tool "api_${name}"?`, "The bot will no longer be able to call it.", "Remove", () => {
      onPatch({ rest_tools: restTools.filter((t) => t.name !== name) });
      setNotice(`REST tool removed in the draft. ${SAVE_HINT}`);
    });
  }

  function toggleRest(name: string, enabled: boolean): void {
    onPatch({ rest_tools: restTools.map((t) => (t.name === name ? { ...t, enabled } : t)) });
  }

  // --- the cards ------------------------------------------------------------
  const cards: {
    id: string;
    label: string;
    via: string;
    detail: string;
    actions?: preact.ComponentChildren;
  }[] = [];

  if (booking.provider === "none") {
    cards.push({
      id: "calendar",
      label: "Calendar",
      via: "Not connected",
      detail: "No calendar, so the bot takes booking requests and passes them to staff.",
    });
  } else {
    cards.push({
      id: "calendar",
      label: "Calendar",
      via: booking.provider === "mcp_calcom" ? "Cal.com MCP (OAuth)" : booking.provider === "calcom" ? "Cal.com API" : "Built-in test calendar",
      detail: booking.event_type_id ? `Event type ${booking.event_type_id}` : "",
      actions: isOperator && (
        <button class="admin-btn admin-btn--secondary" onClick={disconnectCalendar}>
          Disconnect
        </button>
      ),
    });
  }

  if (notifications.provider === "twilio") {
    cards.push({
      id: "sms",
      label: "SMS",
      via: "Twilio",
      detail: notifications.from_number ? `Sends from ${notifications.from_number}` : "",
      actions: isOperator && (
        <button class="admin-btn admin-btn--secondary" onClick={removeSms}>
          Disconnect
        </button>
      ),
    });
  }

  for (const channel of alertChannels) {
    cards.push({
      id: `alert:${channel}`,
      label: "Staff alerts",
      via: channel === "slack" ? "Slack" : channel === "ntfy" ? "ntfy push" : "SMS",
      detail: "",
      actions: isOperator && (
        <button class="admin-btn admin-btn--secondary" onClick={() => removeAlert(channel)}>
          Remove
        </button>
      ),
    });
  }

  for (const s of mcpServers) {
    cards.push({
      id: `mcp:${s.name}`,
      label: s.name,
      via: "MCP server",
      detail: s.url ? s.url.split("?")[0] : "",
      actions: isOperator && (
        <>
          <CheckboxField label="On" checked={s.enabled} onChange={(v) => toggleMcp(s.name, v)} />
          <button class="admin-btn admin-btn--secondary" onClick={() => removeMcp(s.name)}>
            Remove
          </button>
        </>
      ),
    });
  }

  for (const t of restTools) {
    cards.push({
      id: `rest:${t.name}`,
      label: `api_${t.name}`,
      via: `REST API · ${t.method}`,
      detail: t.description,
      actions: isOperator && (
        <>
          <CheckboxField label="On" checked={t.enabled} onChange={(v) => toggleRest(t.name, v)} />
          <button class="admin-btn admin-btn--secondary" onClick={() => removeRest(t.name)}>
            Remove
          </button>
        </>
      ),
    });
  }

  // Read-only, server-only entries (phone line, WhatsApp).
  for (const c of server ?? []) {
    if ((c.kind === "voice" || c.kind === "whatsapp") && !cards.some((x) => x.id === c.id)) {
      cards.push({ id: c.id, label: c.label, via: c.via, detail: c.detail });
    }
  }

  return (
    <div class="admin-section">
      <h2>Connections</h2>
      <p class="admin-muted">
        Everything this bot reaches outside itself. Keys go straight into the vault and are never
        shown again; the connection itself goes live when you save and deploy.
      </p>
      {error && <div class="admin-error-banner">{error}</div>}
      {notice && <div class="admin-tile" style={{ marginBottom: "0.75rem" }}>{notice}</div>}

      <div class="admin-connections">
        {cards.map((card) => {
          const live = byId.get(card.id);
          const status = live?.status ?? "unsaved";
          return (
            <div class="admin-connection" key={card.id}>
              <div class="admin-connection-head">
                <strong>{card.label}</strong>
                <span class="admin-muted">{live?.via ?? card.via}</span>
                <StatusPill status={status} />
              </div>
              <div class="admin-muted admin-connection-detail">
                {status === "unsaved" ? "Not saved yet — save the draft to check it." : live?.detail || card.detail}
              </div>
              {live && live.secrets.length > 0 && (
                <div class="admin-connection-secrets">
                  {live.secrets.map((s) => (
                    <SecretRow
                      key={s.name}
                      name={s.name}
                      present={s.present}
                      disabled={!isOperator}
                      onSave={async (value) => {
                        if (await storeSecret(s.name, value)) {
                          setNotice(`Key ${s.name} stored.`);
                          reload();
                        }
                      }}
                    />
                  ))}
                </div>
              )}
              {card.actions && <div class="admin-field-row admin-connection-actions">{card.actions}</div>}
            </div>
          );
        })}
      </div>

      {isOperator && (
        <div class="admin-field" style={{ marginTop: "1rem" }}>
          <label>+ Add connection</label>
          <select
            value={adding}
            onChange={(e) => {
              setNotice(null);
              setAdding((e.target as HTMLSelectElement).value as AddKind);
            }}
          >
            <option value="">Choose what to connect…</option>
            {ADD_OPTIONS.map((o) => (
              <option value={o.value} key={o.value}>
                {o.label} — {o.hint}
              </option>
            ))}
          </select>
        </div>
      )}

      {adding === "calendar" && (
        <CalendarForm
          onCancel={() => setAdding("")}
          onSubmit={async (eventTypeId, apiKey) => {
            if (!(await storeSecret("calcom_api_key", apiKey))) return;
            onPatch({ booking: { ...booking, provider: "calcom", event_type_id: eventTypeId } });
            done(`Cal.com key stored. ${SAVE_HINT}`);
          }}
        />
      )}
      {adding === "slack" && (
        <SingleSecretForm
          title="Slack staff alerts"
          help="In Slack: your app → Incoming Webhooks → Add New Webhook, pick the channel, copy the URL."
          label="Webhook URL"
          placeholder="https://hooks.slack.com/services/…"
          validate={(v) => (v.startsWith("https://hooks.slack.com/") ? null : "That isn't a Slack webhook URL.")}
          onCancel={() => setAdding("")}
          onSubmit={async (value) => {
            if (!(await storeSecret("SLACK_WEBHOOK_URL", value))) return;
            onPatch({ emergency: { ...emergency, alert_channels: unique([...alertChannels, "slack"]) } });
            done(`Slack webhook stored. ${SAVE_HINT}`);
          }}
        />
      )}
      {adding === "ntfy" && (
        <SingleSecretForm
          title="ntfy push alerts"
          help="Install the ntfy app, tap +, and subscribe to this exact topic. Anyone who knows the topic can read it, so keep it hard to guess."
          label="Topic"
          initial={`${String(config.tenant_id)}-${Math.random().toString(16).slice(2, 10)}`}
          validate={(v) => (/^[A-Za-z0-9_-]{6,64}$/.test(v) ? null : "Use 6-64 letters, digits, - or _.")}
          onCancel={() => setAdding("")}
          onSubmit={async (value) => {
            if (!(await storeSecret("NTFY_TOPIC", value))) return;
            onPatch({ emergency: { ...emergency, alert_channels: unique([...alertChannels, "ntfy"]) } });
            done(`Topic stored. Subscribe to "${value}" in the ntfy app. ${SAVE_HINT}`);
          }}
        />
      )}
      {adding === "sms" && (
        <SmsForm
          initialFrom={notifications.from_number ?? ""}
          onCancel={() => setAdding("")}
          onSubmit={async (sid, token, from) => {
            if (!(await storeSecret("twilio_account_sid", sid))) return;
            if (!(await storeSecret("twilio_auth_token", token))) return;
            onPatch({ notifications: { ...notifications, provider: "twilio", from_number: from } });
            done(`Twilio details stored. ${SAVE_HINT}`);
          }}
        />
      )}
      {adding === "mcp" && (
        <McpForm
          taken={mcpServers.map((s) => s.name)}
          onCancel={() => setAdding("")}
          onSubmit={async (server, key) => {
            if (key && server.auth_secret_ref && !(await storeSecret(server.auth_secret_ref, key))) return;
            onPatch({ mcp_servers: [...mcpServers, server] });
            done(`MCP server added to the draft. ${SAVE_HINT}`);
          }}
        />
      )}
      {adding === "rest" && (
        <RestForm
          taken={restTools.map((t) => t.name)}
          onCancel={() => setAdding("")}
          onSubmit={async (tool, key) => {
            if (key && tool.auth_secret_ref && !(await storeSecret(tool.auth_secret_ref, key))) return;
            onPatch({ rest_tools: [...restTools, tool] });
            done(`REST tool api_${tool.name} added to the draft. ${SAVE_HINT}`);
          }}
        />
      )}

      {pending && (
        <ConfirmDialog
          pending={pending}
          onCancel={() => setPending(null)}
          onConfirm={() => {
            pending.run();
            setPending(null);
          }}
        />
      )}

      {platform.length > 0 && (
        <p class="admin-muted" style={{ marginTop: "1rem", fontSize: "0.8rem" }}>
          Provided by the platform for every bot: {platform.join(", ")}.
        </p>
      )}
    </div>
  );
}

interface PendingConfirm {
  question: string;
  consequence: string;
  confirmLabel: string;
  run: () => void;
}

/** In-page confirmation, styled like the rest of the panel (not the browser's
 *  own pop-up). Escape or a click outside cancels. Keys are deliberately NOT
 *  deleted on removal: the removal only reaches the live bot on deploy, and
 *  deleting a key now would break the live bot before then. */
function ConfirmDialog({
  pending,
  onCancel,
  onConfirm,
}: {
  pending: PendingConfirm;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  useEffect(() => {
    function onKey(event: KeyboardEvent): void {
      if (event.key === "Escape") onCancel();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onCancel]);

  return (
    <div class="admin-modal-backdrop" onClick={onCancel}>
      <div
        class="admin-modal admin-modal--confirm"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="confirm-title"
        onClick={(e) => e.stopPropagation()}
      >
        <div class="admin-modal-header">
          <h2 id="confirm-title">{pending.question}</h2>
          <button class="admin-modal-close" onClick={onCancel} aria-label="Close">
            ✕
          </button>
        </div>
        <p>{pending.consequence}</p>
        <p class="admin-muted">This changes the draft. It takes effect when you save and deploy.</p>
        <div class="admin-field-row admin-modal-actions">
          <button class="admin-btn admin-btn--secondary" onClick={onCancel} autoFocus>
            Cancel
          </button>
          <button class="admin-btn admin-btn--danger" onClick={onConfirm}>
            {pending.confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

function unique(values: string[]): string[] {
  return Array.from(new Set(values));
}

function StatusPill({ status }: { status: string }) {
  const text =
    status === "connected"
      ? "Connected"
      : status === "needs_attention"
        ? "Needs attention"
        : status === "unsaved"
          ? "Unsaved"
          : "Not connected";
  const cls = status === "connected" ? "admin-badge admin-badge--ok" : status === "needs_attention" ? "admin-badge admin-badge--warn" : "admin-badge";
  return <span class={cls}>{text}</span>;
}

function SecretRow({
  name,
  present,
  disabled,
  onSave,
}: {
  name: string;
  present: boolean;
  disabled: boolean;
  onSave: (value: string) => Promise<void>;
}) {
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState("");
  return (
    <div class="admin-field-row" style={{ alignItems: "center" }}>
      <code>{name}</code>
      <span class={present ? "admin-badge admin-badge--ok" : "admin-badge admin-badge--warn"}>
        {present ? "set ✓" : "not set"}
      </span>
      {!disabled && !editing && (
        <button class="admin-btn admin-btn--secondary" onClick={() => setEditing(true)}>
          {present ? "Replace" : "Set"}
        </button>
      )}
      {editing && (
        <>
          <input
            type="password"
            autoComplete="off"
            value={value}
            onInput={(e) => setValue((e.target as HTMLInputElement).value)}
          />
          <button
            class="admin-btn"
            disabled={!value.trim()}
            onClick={async () => {
              await onSave(value.trim());
              setValue("");
              setEditing(false);
            }}
          >
            Save key
          </button>
          <button class="admin-btn admin-btn--secondary" onClick={() => setEditing(false)}>
            Cancel
          </button>
        </>
      )}
    </div>
  );
}

function FormShell({
  title,
  help,
  children,
  submitLabel,
  canSubmit,
  onSubmit,
  onCancel,
}: {
  title: string;
  help?: string;
  children: preact.ComponentChildren;
  submitLabel: string;
  canSubmit: boolean;
  onSubmit: () => void;
  onCancel: () => void;
}) {
  return (
    <div class="admin-connection admin-connection--form">
      <strong>{title}</strong>
      {help && <p class="admin-muted">{help}</p>}
      {children}
      <div class="admin-field-row" style={{ marginTop: "0.5rem" }}>
        <button class="admin-btn" disabled={!canSubmit} onClick={onSubmit}>
          {submitLabel}
        </button>
        <button class="admin-btn admin-btn--secondary" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  );
}

function SecretInput({
  label,
  value,
  onChange,
  placeholder,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  placeholder?: string;
}) {
  return (
    <div class="admin-field">
      <label>{label}</label>
      <input
        type="password"
        autoComplete="off"
        placeholder={placeholder}
        value={value}
        onInput={(e) => onChange((e.target as HTMLInputElement).value)}
      />
    </div>
  );
}

function CalendarForm({
  onSubmit,
  onCancel,
}: {
  onSubmit: (eventTypeId: number, apiKey: string) => void;
  onCancel: () => void;
}) {
  const [eventType, setEventType] = useState(0);
  const [key, setKey] = useState("");
  return (
    <FormShell
      title="Connect a Cal.com calendar"
      help="Cal.com → Settings → Developer → API Keys for the key; the event type ID is the number in the event type's URL. Cal.com then decides which times are bookable."
      submitLabel="Save key and connect"
      canSubmit={eventType > 0 && key.trim().length > 0}
      onSubmit={() => onSubmit(eventType, key.trim())}
      onCancel={onCancel}
    >
      <NumberField label="Event type ID" value={eventType} onChange={setEventType} />
      <SecretInput label="Cal.com API key" value={key} onChange={setKey} placeholder="cal_live_…" />
    </FormShell>
  );
}

function SingleSecretForm({
  title,
  help,
  label,
  placeholder,
  initial = "",
  validate,
  onSubmit,
  onCancel,
}: {
  title: string;
  help: string;
  label: string;
  placeholder?: string;
  initial?: string;
  validate: (v: string) => string | null;
  onSubmit: (value: string) => void;
  onCancel: () => void;
}) {
  const [value, setValue] = useState(initial);
  const problem = value.trim() ? validate(value.trim()) : null;
  return (
    <FormShell
      title={title}
      help={help}
      submitLabel="Save and connect"
      canSubmit={!!value.trim() && !problem}
      onSubmit={() => onSubmit(value.trim())}
      onCancel={onCancel}
    >
      {initial ? (
        <TextField label={label} value={value} onChange={setValue} error={problem ?? undefined} />
      ) : (
        <>
          <SecretInput label={label} value={value} onChange={setValue} placeholder={placeholder} />
          {problem && <span class="admin-field-error">{problem}</span>}
        </>
      )}
    </FormShell>
  );
}

function SmsForm({
  initialFrom,
  onSubmit,
  onCancel,
}: {
  initialFrom: string;
  onSubmit: (sid: string, token: string, from: string) => void;
  onCancel: () => void;
}) {
  const [sid, setSid] = useState("");
  const [token, setToken] = useState("");
  const [from, setFrom] = useState(initialFrom);
  return (
    <FormShell
      title="Connect Twilio SMS"
      help="From the Twilio console: Account SID and Auth Token, plus a number this account can send from (E.164, e.g. +15551234567)."
      submitLabel="Save and connect"
      canSubmit={sid.startsWith("AC") && !!token.trim() && /^\+\d{6,15}$/.test(from.trim())}
      onSubmit={() => onSubmit(sid.trim(), token.trim(), from.trim())}
      onCancel={onCancel}
    >
      <TextField label="Account SID" value={sid} onChange={setSid} />
      <SecretInput label="Auth token" value={token} onChange={setToken} />
      <TextField label="Send from number" value={from} onChange={setFrom} />
    </FormShell>
  );
}

type AuthStyle = "none" | "bearer" | "header" | "query";

function AuthFields({
  style,
  onStyle,
  headerName,
  onHeaderName,
  queryName,
  onQueryName,
  keyValue,
  onKey,
}: {
  style: AuthStyle;
  onStyle: (s: AuthStyle) => void;
  headerName: string;
  onHeaderName: (v: string) => void;
  queryName: string;
  onQueryName: (v: string) => void;
  keyValue: string;
  onKey: (v: string) => void;
}) {
  return (
    <>
      <div class="admin-field">
        <label>Authentication</label>
        <select value={style} onChange={(e) => onStyle((e.target as HTMLSelectElement).value as AuthStyle)}>
          <option value="none">None</option>
          <option value="bearer">API key as "Authorization: Bearer …"</option>
          <option value="header">API key in a custom header</option>
          <option value="query">API key as a URL parameter</option>
        </select>
      </div>
      {style === "header" && <TextField label="Header name" value={headerName} onChange={onHeaderName} />}
      {style === "query" && <TextField label="Parameter name" value={queryName} onChange={onQueryName} />}
      {style !== "none" && <SecretInput label="API key" value={keyValue} onChange={onKey} />}
    </>
  );
}

function applyAuth(
  url: string,
  style: AuthStyle,
  headerName: string,
  queryName: string,
): { url: string; headers: Record<string, string> } {
  if (style === "bearer") return { url, headers: { Authorization: "Bearer ${secret}" } };
  if (style === "header") return { url, headers: { [headerName.trim()]: "${secret}" } };
  if (style === "query") {
    const sep = url.includes("?") ? "&" : "?";
    return { url: `${url}${sep}${encodeURIComponent(queryName.trim())}=\${secret}`, headers: {} };
  }
  return { url, headers: {} };
}

function authComplete(style: AuthStyle, headerName: string, queryName: string, key: string): boolean {
  if (style === "none") return true;
  if (!key.trim()) return false;
  if (style === "header") return /^[A-Za-z0-9-]{1,64}$/.test(headerName.trim());
  if (style === "query") return /^[A-Za-z0-9_.-]{1,64}$/.test(queryName.trim());
  return true;
}

function McpForm({
  taken,
  onSubmit,
  onCancel,
}: {
  taken: string[];
  onSubmit: (server: McpServerValue, key: string) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [tools, setTools] = useState("");
  const [style, setStyle] = useState<AuthStyle>("bearer");
  const [headerName, setHeaderName] = useState("X-API-Key");
  const [queryName, setQueryName] = useState("api_key");
  const [key, setKey] = useState("");

  const nameProblem = !name
    ? null
    : !MCP_NAME_RE.test(name)
      ? "Lowercase letters, digits, - and _ only."
      : taken.includes(name)
        ? "Already used."
        : null;
  const urlProblem = url && !url.startsWith("https://") ? "Must start with https://" : null;
  const secretRef = style === "none" ? null : secretNameFor("MCP", name || "server");
  const ok = !!name && !nameProblem && !!url && !urlProblem && authComplete(style, headerName, queryName, key);

  return (
    <FormShell
      title="Add an MCP server"
      help="Its tools appear to the bot as <name>_<tool>. Leave the tool list empty to offer all of them."
      submitLabel="Add server"
      canSubmit={ok}
      onSubmit={() => {
        const auth = applyAuth(url.trim(), style, headerName, queryName);
        onSubmit(
          {
            name,
            enabled: true,
            transport: "http",
            url: auth.url,
            headers: auth.headers,
            tool_allowlist: tools.split(",").map((t) => t.trim()).filter(Boolean),
            auth_secret_ref: secretRef,
          },
          key.trim(),
        );
      }}
      onCancel={onCancel}
    >
      <TextField label="Name" value={name} onChange={setName} error={nameProblem ?? undefined} />
      <TextField label="Server URL" value={url} onChange={setUrl} error={urlProblem ?? undefined} />
      <TextField label="Only these tools (comma-separated, optional)" value={tools} onChange={setTools} />
      <AuthFields
        style={style}
        onStyle={setStyle}
        headerName={headerName}
        onHeaderName={setHeaderName}
        queryName={queryName}
        onQueryName={setQueryName}
        keyValue={key}
        onKey={setKey}
      />
    </FormShell>
  );
}

function RestForm({
  taken,
  onSubmit,
  onCancel,
}: {
  taken: string[];
  onSubmit: (tool: RestToolValue, key: string) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [method, setMethod] = useState<RestToolValue["method"]>("GET");
  const [url, setUrl] = useState("");
  const [params, setParams] = useState<RestParamValue[]>([]);
  const [style, setStyle] = useState<AuthStyle>("none");
  const [headerName, setHeaderName] = useState("X-API-Key");
  const [queryName, setQueryName] = useState("api_key");
  const [key, setKey] = useState("");

  const nameProblem = !name
    ? null
    : !TOOL_NAME_RE.test(name)
      ? "Lowercase letters, digits and _ ; start with a letter."
      : taken.includes(name)
        ? "Already used."
        : null;
  const urlProblem = url && !url.startsWith("https://") ? "Must start with https://" : null;
  const paramProblem = params.find((p) => {
    if (!/^[A-Za-z_][A-Za-z0-9_]{0,40}$/.test(p.name)) return true;
    if (p.location === "path" && !url.includes(`{${p.name}}`)) return true;
    if (p.location === "body" && (method === "GET" || method === "DELETE")) return true;
    return false;
  });
  const ok =
    !!name &&
    !nameProblem &&
    description.trim().length > 0 &&
    !!url &&
    !urlProblem &&
    !paramProblem &&
    new Set(params.map((p) => p.name)).size === params.length &&
    authComplete(style, headerName, queryName, key);

  function setParam(i: number, patch: Partial<RestParamValue>): void {
    setParams(params.map((p, j) => (j === i ? { ...p, ...patch } : p)));
  }

  return (
    <FormShell
      title="Add a REST API tool"
      help="The bot sees it as api_<name> and decides when to call it from the description. Use {param} in the URL for path values. Only https; private network addresses are always refused, and the answer is shown to the bot as untrusted data."
      submitLabel="Add tool"
      canSubmit={ok}
      onSubmit={() => {
        const auth = applyAuth(url.trim(), style, headerName, queryName);
        onSubmit(
          {
            name,
            description: description.trim(),
            enabled: true,
            method,
            url: auth.url,
            headers: auth.headers,
            auth_secret_ref: style === "none" ? null : secretNameFor("API", name),
            params,
          },
          key.trim(),
        );
      }}
      onCancel={onCancel}
    >
      <TextField label="Name" value={name} onChange={setName} error={nameProblem ?? undefined} />
      <TextAreaField
        label="What it does — the bot reads this to decide when to call it"
        value={description}
        onChange={setDescription}
      />
      <div class="admin-field-row">
        <div class="admin-field">
          <label>Method</label>
          <select value={method} onChange={(e) => setMethod((e.target as HTMLSelectElement).value as RestToolValue["method"])}>
            {["GET", "POST", "PUT", "PATCH", "DELETE"].map((m) => (
              <option value={m} key={m}>
                {m}
              </option>
            ))}
          </select>
        </div>
        <TextField label="URL" value={url} onChange={setUrl} error={urlProblem ?? undefined} />
      </div>

      <div class="admin-field">
        <label>Parameters the bot fills in</label>
        {params.map((p, i) => (
          <div class="admin-field-row" key={i} style={{ alignItems: "end" }}>
            <TextField label="Name" value={p.name} onChange={(v) => setParam(i, { name: v })} />
            <div class="admin-field">
              <label>Type</label>
              <select value={p.type} onChange={(e) => setParam(i, { type: (e.target as HTMLSelectElement).value as RestParamValue["type"] })}>
                <option value="string">text</option>
                <option value="number">number</option>
                <option value="integer">whole number</option>
                <option value="boolean">yes/no</option>
              </select>
            </div>
            <div class="admin-field">
              <label>Goes in</label>
              <select value={p.location} onChange={(e) => setParam(i, { location: (e.target as HTMLSelectElement).value as RestParamValue["location"] })}>
                <option value="query">URL parameter</option>
                <option value="path">URL path {"{name}"}</option>
                <option value="body">JSON body</option>
              </select>
            </div>
            <CheckboxField label="Required" checked={p.required} onChange={(v) => setParam(i, { required: v })} />
            <TextField label="Description" value={p.description} onChange={(v) => setParam(i, { description: v })} />
            <button class="admin-btn admin-btn--secondary" onClick={() => setParams(params.filter((_, j) => j !== i))}>
              ✕
            </button>
          </div>
        ))}
        <button
          class="admin-btn admin-btn--secondary"
          onClick={() => setParams([...params, { name: "", type: "string", location: "query", required: true, description: "" }])}
        >
          + Add parameter
        </button>
        {paramProblem && (
          <span class="admin-field-error">
            Check parameter "{paramProblem.name || "(unnamed)"}": a path parameter needs {"{name}"} in the URL, and GET/DELETE can't have body fields.
          </span>
        )}
      </div>

      <AuthFields
        style={style}
        onStyle={setStyle}
        headerName={headerName}
        onHeaderName={setHeaderName}
        queryName={queryName}
        onQueryName={setQueryName}
        keyValue={key}
        onKey={setKey}
      />
    </FormShell>
  );
}

