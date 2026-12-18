import { lazy, type ComponentType } from 'react'
import type { RouteObject } from 'react-router-dom'
import { useRoutes } from 'react-router-dom'

function lazyRoute<T extends ComponentType>(loader: () => Promise<T>) {
  return lazy(async () => ({ default: await loader() }))
}

const SettingsRoute = lazyRoute(() =>
  import('./routes/SettingsRoute').then((module) => module.SettingsRoute)
)

const DesktopShell = lazyRoute(() =>
  import('./components/DesktopShell').then((module) => module.DesktopShell)
)
const DesktopDashboardRoute = lazyRoute(() =>
  import('./routes/desktop/DesktopDashboardRoute').then((module) => module.DesktopDashboardRoute)
)
const DesktopTasksRoute = lazyRoute(() =>
  import('./routes/desktop/DesktopTasksRoute').then((module) => module.DesktopTasksRoute)
)
const DesktopCreateTaskRoute = lazyRoute(() =>
  import('./routes/desktop/DesktopCreateTaskRoute').then((module) => module.DesktopCreateTaskRoute)
)
const DesktopTaskDetailRoute = lazyRoute(() =>
  import('./routes/desktop/DesktopTaskDetailRoute').then((module) => module.DesktopTaskDetailRoute)
)
const DesktopCaptureRoute = lazyRoute(() =>
  import('./routes/desktop/DesktopCaptureRoute').then((module) => module.DesktopCaptureRoute)
)
const DesktopCompletedRoute = lazyRoute(() =>
  import('./routes/desktop/DesktopCompletedRoute').then((module) => module.DesktopCompletedRoute)
)
const DesktopGroupsRoute = lazyRoute(() =>
  import('./routes/desktop/DesktopGroupsRoute').then((module) => module.DesktopGroupsRoute)
)
const DesktopGroupDetailRoute = lazyRoute(() =>
  import('./routes/desktop/DesktopGroupDetailRoute').then((module) => module.DesktopGroupDetailRoute)
)

const desktopRoutes: RouteObject[] = [{
    path: '/',
    element: <DesktopShell />,
    children: [
      {
        index: true,
        element: <DesktopDashboardRoute />
      },
      {
        path: 'tasks',
        element: <DesktopTasksRoute />
      },
      {
        path: 'tasks/new',
        element: <DesktopCreateTaskRoute />
      },
      {
        path: 'tasks/:taskId',
        element: <DesktopTaskDetailRoute />
      },
      {
        path: 'capture',
        element: <DesktopCaptureRoute />
      },
      {
        path: 'completed',
        element: <DesktopCompletedRoute />
      },
      {
        path: 'groups',
        element: <DesktopGroupsRoute />
      },
      {
        path: 'groups/:groupId',
        element: <DesktopGroupDetailRoute />
      },
      {
        path: 'settings',
        element: <SettingsRoute />
      }
    ]
  }]

export function DesktopRoutes() { return useRoutes(desktopRoutes) }
