import { notFound } from "next/navigation";
import { OperationsConsole } from "@/components/operations/OperationsConsole";
import "@/styles/operations.css";

export const metadata = { title: "Disruption control" };

export default function OperationsPage() {
  if (process.env.NEXT_PUBLIC_LOCAL_OPERATIONS !== "1") notFound();
  return <OperationsConsole />;
}
