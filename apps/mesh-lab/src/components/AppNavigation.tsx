import { AudioLines, FlaskConical, SlidersHorizontal } from "lucide-react";

interface AppNavigationProps {
  active: "judge" | "lab" | "proof";
}

export function AppNavigation({ active }: AppNavigationProps) {
  return (
    <nav className="page-tabs" aria-label="Project views">
      <a className={active === "lab" ? "active" : ""} href="/"><SlidersHorizontal size={13} /> Lab</a>
      <a className={active === "judge" ? "active" : ""} href="/judge"><FlaskConical size={13} /> Listening</a>
      <a className={active === "proof" ? "active" : ""} href="/proof"><AudioLines size={13} /> Arrange</a>
    </nav>
  );
}
