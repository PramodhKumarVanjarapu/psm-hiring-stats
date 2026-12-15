import { useQuery } from "@tanstack/react-query";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import { Empty, ErrorNote, Loading, PageHeader, Section, Table, Td } from "../components/ui";
import { date } from "../format";
import { CreateShortlist } from "../shortlisting/CreateShortlist";
import { RunResults } from "../shortlisting/RunResults";
import { BASE, type Shortlist } from "../shortlisting/types";

export function ResumeShortlistingPage() {
  const { id } = useParams();
  const [params] = useSearchParams();
  const { can } = useAuth();
  const history = useQuery({ queryKey: ["shortlists"], queryFn: () => api<Shortlist[]>(BASE), enabled: !id });
  if (id) return <RunResults key={id} id={id} />;
  const source = params.get("source") || "";
  const job = params.get("job") || "";
  return <>
    <PageHeader title="Resume shortlisting" sub="Analyse resumes, verify GitHub evidence, rank candidates and map placement data in one workspace." />
    {can("editor") && <Section title={source ? "Create a run from saved results" : "Create a shortlist"}><CreateShortlist key={`${source}:${job}`} job={job} source={source} /></Section>}
    <Section title="Recent shortlists">
      {history.isLoading ? <Loading /> : history.error ? <ErrorNote error={history.error} /> : !history.data?.length ? <Empty title="No shortlists yet" /> :
        <Table head={["Shortlist", "Job", "Created", "Status", "Processed"]}>{history.data.map((run) => <tr key={run.id}><Td><Link className="font-medium text-primary hover:underline" to={`/resume-shortlisting/${run.id}`}>{run.title}</Link></Td><Td>{run.job_id || "—"}</Td><Td>{date(run.created_at, true)}</Td><Td>{run.status}</Td><Td>{run.completed} / {run.total}</Td></tr>)}</Table>}
    </Section>
  </>;
}
