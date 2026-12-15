import type { Metadata } from "next";
import { Inter } from "next/font/google";
import { DirectionProvider } from "@/components/foundations/direction/direction";
import "@/styles/globals.css";

const inter = Inter({ variable: "--font-inter", subsets: ["latin"], axes: ["opsz"] });

export const metadata: Metadata = {
  title: "Hourly Tracker · BoardUI draft",
  description: "A draft of the hourly tracker built on BoardUI components.",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en-IN" dir="ltr" className={`${inter.variable} h-full antialiased`}>
      <body className="min-h-full bg-background-full">
        <DirectionProvider locale="en-IN">{children}</DirectionProvider>
      </body>
    </html>
  );
}
