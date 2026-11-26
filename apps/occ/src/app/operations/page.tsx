import { notFound } from "next/navigation";
import { OperationsConsole } from "@/components/operations/OperationsConsole";
import "@/styles/operations.css";
import "@/styles/operations-b.css";

export const metadata = { title: "Plan cuts" };

export default function OperationsPage() {
  if (process.env.NEXT_PUBLIC_LOCAL_OPERATIONS !== "1") notFound();
  return <OperationsConsole />;
}
