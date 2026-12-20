import "./globals.css";
import type { Metadata, Viewport } from "next";
import { Be_Vietnam_Pro, Geist_Mono } from "next/font/google";
import { AppShell } from "./shell";

const beVietnamPro = Be_Vietnam_Pro({ subsets: ["latin", "vietnamese"], weight: ["400", "500", "600", "700", "800"], variable: "--font-be-vietnam-pro", display: "swap" });
const geistMono = Geist_Mono({ subsets: ["latin"], variable: "--font-geist-mono", display: "swap" });

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",  // iOS: phủ kín màn hình, nội dung tự tránh Dynamic Island/Home bar bằng env(safe-area-inset-*)
  themeColor: "#2563eb",
};

export const metadata: Metadata = {
  title: "Ads Business OS — Quản trị Kinh doanh Ads",
  applicationName: "VEX TECH",
  appleWebApp: { capable: true, title: "VEX TECH", statusBarStyle: "default" },
  icons: { icon: "/vextech-icon-192.png", apple: "/vextech-icon-192.png" },
  description: "Dashboard điều hành hoạt động kinh doanh tài khoản quảng cáo Meta Ads, Ví USDT và Sàn đối tác",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="vi" data-theme="light" className={`${beVietnamPro.variable} ${geistMono.variable}`} suppressHydrationWarning>
      <body suppressHydrationWarning>
        <script dangerouslySetInnerHTML={{ __html: `try{var t=localStorage.getItem('adsos.theme')||'light';document.documentElement.dataset.theme=t;document.documentElement.classList.toggle('dark',t==='dark')}catch(e){}` }} />
        <AppShell>{children}</AppShell>
      </body>
    </html>
  );
}
