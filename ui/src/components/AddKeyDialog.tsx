/**
 * Asks for a new key's name and lifetime before it is made. The key itself is
 * then shown once by the page (POST /api/apps/{name}/keys: days 1–366, name ≤ 100).
 */
import { useState, type FormEvent } from "react";
import { ErrorBox } from "./ui/feedback";
import { Dialog } from "./ui/overlay";
import { Button, cx, Field, Input } from "./ui/primitives";

export const KEY_DAYS = [30, 90, 180, 365] as const;

export function AddKeyDialog({
  open,
  app,
  onClose,
  onCreate,
  busy,
  error,
}: {
  open: boolean;
  app: string;
  onClose: () => void;
  onCreate: (body: { name: string; days: number }) => void;
  busy?: boolean;
  error?: unknown;
}) {
  return (
    <Dialog open={open} onClose={onClose} title={`Add a key to ${app}`} dismissible={!busy}>
      {/* Mounted only while open, so it starts from the defaults each time. */}
      {open && <AddKeyForm onClose={onClose} onCreate={onCreate} busy={busy} error={error} />}
    </Dialog>
  );
}

function AddKeyForm({ onClose, onCreate, busy, error }: { onClose: () => void; onCreate: (body: { name: string; days: number }) => void; busy?: boolean; error?: unknown }) {
  const [name, setName] = useState("second key");
  const [days, setDays] = useState(90);
  const expires = new Date(Date.now() + days * 86_400_000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    onCreate({ name: name.trim() || "second key", days });
  };
  return (
    <form onSubmit={submit} className="grid gap-4">
      <p className="text-muted">The key is shown once, right after you create it. The app's other key keeps working until you delete it.</p>
      <Field label="Name" help="Helps you tell the keys apart, for example where it is used.">
        {(p) => <Input {...p} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />}
      </Field>
      <fieldset className="grid gap-1.5">
        <legend className="mb-1.5 text-[13px] font-medium text-ink">Expires after</legend>
        <div className="flex flex-wrap gap-2">
          {KEY_DAYS.map((d) => (
            <label
              key={d}
              className={cx(
                "flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-1.5 text-[13px] has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-[var(--focus)]",
                days === d ? "border-accent bg-accent-soft text-ink" : "border-rule text-muted hover:text-ink",
              )}
            >
              <input type="radio" name="key-days" value={d} checked={days === d} onChange={() => setDays(d)} className="accent-[var(--accent)]" />
              {d} days
            </label>
          ))}
        </div>
        <p className="text-[12.5px] text-muted">Expires on {expires}. You get a reminder on the overview two weeks before.</p>
      </fieldset>
      <ErrorBox error={error} what="Adding a key" />
      <div className="flex flex-wrap justify-end gap-2 pt-2">
        <Button variant="quiet" onClick={onClose} disabled={busy}>
          Cancel
        </Button>
        <Button type="submit" busy={busy} edits>
          Create key
        </Button>
      </div>
    </form>
  );
}
