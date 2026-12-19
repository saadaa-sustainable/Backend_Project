import type { Metadata } from "next";
import { Inter, Geist } from "next/font/google";
import { DirectionProvider } from "@/components/foundations/direction/direction";
import "@/styles/globals.css";
import { cn } from "@/lib/utils";

const geist = Geist({subsets:['latin'],variable:'--font-sans'});

const inter = Inter({ variable: "--font-inter", subsets: ["latin"], axes: ["opsz"] });

export const metadata: Metadata = {
  title: "Internal Database Analytical Tool · draft",
  description: "A design draft of the internal analytics and admin tool.",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en-IN" dir="ltr" className={cn("h-full", "antialiased", inter.variable, "font-sans", geist.variable)}>
      <body className="min-h-full bg-background-full">
        <DirectionProvider locale="en-IN">{children}</DirectionProvider>
      </body>
    </html>
  );
}
