import type { Metadata } from 'next';
import './globals.css';
import { Providers } from '@/components/providers';

export const metadata: Metadata = {
  title: 'Aegis Cloud - Enterprise AI Runtime Security Platform',
  description: 'Enterprise AI Runtime Security Platform providing real-time prompt protection, tool gating, and governance.',
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className="dark">
      <body className="font-sans antialiased bg-background text-foreground min-h-screen selection:bg-sky-500/20">
        <Providers>
          {children}
        </Providers>
      </body>
    </html>
  );
}
