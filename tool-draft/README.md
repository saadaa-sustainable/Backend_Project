# Internal Database Analytical Tool · design draft

A draft redesign of the backend dashboard (`admin/`), on BoardUI and ReUI. It
reads the same API and changes nothing in `admin/`.

    npm ci
    npm run dev -- -p 3020        # http://localhost:3020

The API is proxied (`/api/core/*`), so there is no cross-origin call. It
defaults to `http://localhost:8002`; set `TOOL_API` to point elsewhere.

- **Shell, figures, charts**: BoardUI (`src/components/base`, `tool/kit.tsx`).
- **Tables**: ReUI's data grid in a Frame, through one wrapper, `tool/grid.tsx`.
- **Screens**: `tool/screens.tsx`. The navigation in `app/page.tsx` lists every
  section of today's dashboard; a green dot marks the ones redesigned here.
