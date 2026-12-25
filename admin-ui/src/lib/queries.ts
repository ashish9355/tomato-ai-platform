import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { api } from '../api'

export function useTeams(includeEval = false) {
  return useQuery({
    queryKey: ['teams', includeEval],
    queryFn: () => api.teams(includeEval),
    placeholderData: keepPreviousData,
  })
}

export function useModels() {
  return useQuery({ queryKey: ['models'], queryFn: api.models, staleTime: 60_000 })
}

export function useRoutePolicies() {
  return useQuery({ queryKey: ['routes'], queryFn: api.routes })
}

export function usePrompts() {
  return useQuery({ queryKey: ['prompts'], queryFn: api.prompts })
}

export function useDatasets() {
  return useQuery({ queryKey: ['datasets'], queryFn: api.datasets })
}
