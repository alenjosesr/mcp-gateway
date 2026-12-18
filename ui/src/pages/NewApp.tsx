/** Create an app: name, rules, first key. Then the key is shown once. */
import { useState, type FormEvent } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { post } from "../api/client";
import type { AppCreated, AppIn, Rule } from "../api/types";
import { KeyReveal } from "../components/KeyReveal";
import { emptyRules, RulesEditor } from "../components/RulesEditor";
import { ErrorBox, PageHeader } from "../components/ui/feedback";
import { Button, ButtonLink, Field, Input, Panel } from "../components/ui/primitives";

const NAME_RE = /^[a-z0-9]+(-[a-z0-9]+)*$/;

export function NewAppPage() {
  const [params] = useSearchParams();
  const queryClient = useQueryClient();
  const preset = params.get("server");
  const [name, setName] = useState("");
  const [title, setTitle] = useState("");
  const [owner, setOwner] = useState("");
  const [limit, setLimit] = useState(600);
  const [days, setDays] = useState(90);
  const [rules, setRules] = useState<Rule[]>(preset ? [{ server: preset, tools: [] }] : []);
  const create = useMutation({
    mutationFn: () => post<AppCreated>("/api/apps", { name, title, owner, calls_per_minute: limit, key_days: days, rules } satisfies AppIn),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["apps"] });
      queryClient.invalidateQueries({ queryKey: ["overview"] });
      queryClient.invalidateQueries({ queryKey: ["tools"] });
    },
  });
  const nameError = name && !NAME_RE.test(name) ? "Use lowercase letters, digits and single '-', up to 40 characters." : undefined;
  const empty = emptyRules(rules);

  if (create.data) {
    return (
      <>
        <PageHeader title={`${create.data.name} is ready`} question="One more step: connect it." actions={<ButtonLink to={`/apps/${create.data.name}`} variant="quiet">Open the app</ButtonLink>} />
        <KeyReveal app={create.data.name} created={create.data} />
      </>
    );
  }

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (name && !nameError && !empty.length) create.mutate();
  };

  return (
    <>
      <PageHeader title="Create an app" question="An app is anything that calls the gateway. Nothing is allowed unless a rule allows it." />
      <form onSubmit={submit} className="grid max-w-[860px] gap-5">
        <Panel strong className="grid gap-4 p-6">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <Field label="Name" error={nameError} help="For example support-assistant.">
              {(p) => <Input {...p} mono autoFocus maxLength={40} value={name} onChange={(e) => setName(e.target.value)} />}
            </Field>
            <Field label="Title" optional>
              {(p) => <Input {...p} value={title} onChange={(e) => setTitle(e.target.value)} />}
            </Field>
          </div>
          <Field label="Owner" optional help="Who to ask about this app.">
            {(p) => <Input {...p} value={owner} onChange={(e) => setOwner(e.target.value)} />}
          </Field>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <Field label="Calls per minute" help="Per gateway copy.">
              {(p) => <Input {...p} type="number" min={1} max={100000} value={limit} onChange={(e) => setLimit(Number(e.target.value))} />}
            </Field>
            <Field label="Key lifetime (days)" help="At most 366. You can add a second key before it expires.">
              {(p) => <Input {...p} type="number" min={1} max={366} value={days} onChange={(e) => setDays(Number(e.target.value))} />}
            </Field>
          </div>
        </Panel>
        <Panel className="p-6">
          <h2 className="text-[20px]">What it may use</h2>
          <p className="mb-4 mt-1 text-muted">Pick tools per server. Tools that may change data are marked.</p>
          <RulesEditor rules={rules} onChange={setRules} />
        </Panel>
        <ErrorBox error={create.error} what="Creating the app" />
        <div className="flex items-center justify-end gap-3">
          {empty.length > 0 && <span className="text-[13px] text-warn">Choose at least one tool of {empty.join(", ")}, or remove it.</span>}
          <ButtonLink to="/apps" variant="quiet">
            Cancel
          </ButtonLink>
          <Button type="submit" edits busy={create.isPending} disabled={!name || !!nameError || empty.length > 0}>
            Create app and show its key
          </Button>
        </div>
      </form>
    </>
  );
}
