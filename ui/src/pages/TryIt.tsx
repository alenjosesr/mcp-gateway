/**
 * Try it: why can or can't this app call this tool? Explain never calls it.
 * When the app may call it, an admin can also run it as that app (RunTool),
 * after confirming exactly what is sent.
 */
import { useState, type FormEvent } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { get, post } from "../api/client";
import type { AppSummary, ToolRow, TryResult } from "../api/types";
import { RunTool } from "../components/RunTool";
import { Empty, ErrorBox, PageHeader, SectionTitle, StepList } from "../components/ui/feedback";
import { Button, Field, Input, Panel, Select } from "../components/ui/primitives";

export function TryItPage() {
  const [params] = useSearchParams();
  const apps = useQuery({ queryKey: ["apps"], queryFn: () => get<AppSummary[]>("/api/apps") });
  const tools = useQuery({ queryKey: ["tools"], queryFn: () => get<ToolRow[]>("/api/tools") });
  const [app, setApp] = useState(params.get("app") ?? "");
  const [tool, setTool] = useState(params.get("tool") ?? "");
  const explain = useMutation({ mutationFn: () => post<TryResult>("/api/try", { app, tool }) });
  const [asked, setAsked] = useState<{ app: string; tool: string } | null>(null);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!app || !tool) return;
    setAsked({ app, tool });
    explain.mutate();
  };

  if (apps.data && apps.data.length === 0) {
    return (
      <>
        <PageHeader title="Try it" question="Why can or can't this app call this tool?" />
        <Panel>
          <Empty title="No apps yet" text="Try it explains what the gateway decides for an app. Create an app first." action={{ label: "Create an app", to: "/apps/new" }} />
        </Panel>
      </>
    );
  }

  return (
    <>
      <PageHeader title="Try it" question="Why can or can't this app call this tool? Each step of the decision, without calling anything. If it may, you can then run it as that app." />
      <div className="grid grid-cols-1 gap-5 xl:grid-cols-[380px_minmax(0,1fr)]">
        <Panel strong className="p-6">
          <form onSubmit={submit} className="grid gap-4">
            <Field label="App">
              {(p) => (
                <Select {...p} value={app} onChange={(e) => setApp(e.target.value)}>
                  <option value="">Choose an app</option>
                  {apps.data?.map((a) => (
                    <option key={a.name} value={a.name}>
                      {a.name}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field label="Tool, as apps see it" help="Pick one, or type any name: a tool that doesn't exist is explained too.">
              {(p) => (
                <>
                  <Input {...p} mono list="tool-names" placeholder="tickets_get_ticket" value={tool} onChange={(e) => setTool(e.target.value.trim())} />
                  <datalist id="tool-names">
                    {tools.data?.map((t) => (
                      <option key={t.name} value={t.name} />
                    ))}
                  </datalist>
                </>
              )}
            </Field>
            <Button type="submit" busy={explain.isPending} disabled={!app || !tool}>
              Explain
            </Button>
          </form>
          <ErrorBox error={apps.error ?? tools.error} what="Loading apps and tools" className="mt-4" />
        </Panel>
        <div className="grid min-w-0 content-start gap-5">
        <Panel className="p-6" aria-label="Explanation">
          <div aria-live="polite">
            {!explain.data && !explain.error && <p className="text-muted">Choose an app and a tool, then press Explain.</p>}
            <ErrorBox error={explain.error} what="Explaining" />
            {explain.data && asked && (
              <div key={`${asked.app}/${asked.tool}/${explain.submittedAt}`}>
                <h2 className="mb-1 text-[22px]">
                  <span className={explain.data.allowed ? "text-ok" : "text-bad"}>{explain.data.allowed ? "Allowed" : "Refused"}</span>
                </h2>
                <p className="mb-5 text-muted">
                  <code className="text-ink">{asked.app}</code> calling <code className="text-ink">{asked.tool}</code>
                </p>
                <StepList steps={explain.data.steps} />
              </div>
            )}
          </div>
        </Panel>
        {explain.data?.allowed && explain.data.tool && asked && (
          <Panel className="p-6" aria-labelledby="run-title">
            <SectionTitle id="run-title" aside="Calls the tool for real">
              Run it as {asked.app}
            </SectionTitle>
            <RunTool key={`${asked.app}/${asked.tool}/${explain.submittedAt}`} app={asked.app} tool={asked.tool} served={explain.data.tool} />
          </Panel>
        )}
        </div>
      </div>
    </>
  );
}
