import { lazy, type ComponentType } from 'react'
import { createBrowserRouter } from 'react-router-dom'

import { AppShell } from './components/AppShell'
import { LoginRoute } from './routes/LoginRoute'
import { RootRoute } from './routes/RootRoute'
import { TasksRoute } from './routes/TasksRoute'

function lazyRoute<T extends ComponentType>(loader: () => Promise<T>) {
  return lazy(async () => ({ default: await loader() }))
}

const CaptureRoute = lazyRoute(() =>
  import('./routes/CaptureRoute').then((module) => module.CaptureRoute)
)
const CompletedTasksRoute = lazyRoute(() =>
  import('./routes/CompletedTasksRoute').then((module) => module.CompletedTasksRoute)
)
const ManageGroupsRoute = lazyRoute(() =>
  import('./routes/ManageGroupsRoute').then((module) => module.ManageGroupsRoute)
)
const TaskDetailRoute = lazyRoute(() =>
  import('./routes/TaskDetailRoute').then((module) => module.TaskDetailRoute)
)
const SettingsRoute = lazyRoute(() =>
  import('./routes/SettingsRoute').then((module) => module.SettingsRoute)
)
export const router = createBrowserRouter([
  {
    path: '/',
    element: <RootRoute />,
  },
  {
    path: '/login',
    element: <LoginRoute />
  },
  {
    path: '/',
    element: <AppShell />,
    children: [
      {
        path: 'capture',
        element: <CaptureRoute />
      },
      {
        path: 'tasks',
        element: <TasksRoute />
      },
      {
        path: 'tasks/completed',
        element: <CompletedTasksRoute />
      },
      {
        path: 'tasks/groups',
        element: <ManageGroupsRoute />
      },
      {
        path: 'tasks/:taskId',
        element: <TaskDetailRoute />
      },
      {
        path: 'settings',
        element: <SettingsRoute />
      }
    ]
  }
])
