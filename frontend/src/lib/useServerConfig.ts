import { useEffect, useState } from "react";
import { api } from "../api/client";

export type ServerConfig = {
  demo: boolean;
  registration: boolean;
  http_tool: boolean;
};

// Used when the server does not answer. The server still refuses anything it has turned off.
const FALLBACK: ServerConfig = { demo: false, registration: true, http_tool: true };

/** What this server offers, or null while loading. */
export function useServerConfig(): ServerConfig | null {
  const [config, setConfig] = useState<ServerConfig | null>(null);
  useEffect(() => {
    let current = true;
    api<ServerConfig>("/api/v1/config")
      .catch(() => FALLBACK)
      .then((value) => {
        if (current) setConfig(value);
      });
    return () => {
      current = false;
    };
  }, []);
  return config;
}
