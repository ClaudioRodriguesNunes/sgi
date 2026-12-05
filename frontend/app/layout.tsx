import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "SGI | Primeiro acesso",
  description:
    "Tela pública de primeiro acesso do SGI com orientação inicial e mensagem explícita sobre a ausência de integração real com o IdUFF no V0."
};

type RootLayoutProps = Readonly<{
  children: React.ReactNode;
}>;

export default function RootLayout({ children }: RootLayoutProps) {
  return (
    <html lang="pt-BR">
      <body>{children}</body>
    </html>
  );
}
