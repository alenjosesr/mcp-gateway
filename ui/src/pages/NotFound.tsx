import { Empty, PageHeader } from "../components/ui/feedback";
import { Panel } from "../components/ui/primitives";

export function NotFoundPage() {
  return (
    <>
      <PageHeader title="Not found" />
      <Panel>
        <Empty title="There's no page here" text="The address may be mistyped, or the thing it pointed to was deleted." action={{ label: "Go to the overview", to: "/" }} />
      </Panel>
    </>
  );
}
