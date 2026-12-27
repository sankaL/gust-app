import React, { Suspense } from 'react'
import ReactDOM from 'react-dom/client'
import { RouterProvider } from 'react-router-dom'

import './styles.css'
import { prepareIosStartup } from './lib/bootstrap'
import { createAppQueryClient } from './lib/queryTuning'
import { router } from './router'
import { AppProviders } from './providers'

async function mountApp() {
  const queryClient = createAppQueryClient()
  await prepareIosStartup(queryClient)

  ReactDOM.createRoot(document.getElementById('root')!).render(
    <React.StrictMode>
      <AppProviders queryClient={queryClient}>
        <Suspense fallback={<main className="safe-area-shell min-h-screen bg-surface text-on-surface" />}>
          <RouterProvider router={router} />
        </Suspense>
      </AppProviders>
    </React.StrictMode>
  )
}

void mountApp()
