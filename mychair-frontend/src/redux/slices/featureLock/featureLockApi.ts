import { HTTP_METHODS } from '../../../constants';
import { collectTagsForFeatures } from '../../../config/featureLock';
import type { RootState } from '../../store';
import { API_PATHS } from '../api/apiPaths';
import { baseApi } from '../api/baseApi';
import { ApiResponse } from '../api/Types';
import { executeFeatureLockStatusQuery } from './featureLockQuery';
import {
  clearAllFeatureGrants,
  grantFeatureUnlock,
  setFeatureLockStatus,
} from './featureLockSlice';
import {
  ChangeFeatureLockPinRequest,
  FeatureLockStatusResponse,
  SetFeatureLockPinRequest,
  UpdateFeatureLockSettingsRequest,
  VerifyFeatureLockPinData,
  VerifyFeatureLockPinRequest,
  VerifyFeatureLockPinResponse,
} from './Types';

export const featureLockApi = baseApi.injectEndpoints({
  endpoints: (builder) => ({
    getFeatureLockStatus: builder.query<FeatureLockStatusResponse, void>({
      keepUnusedDataFor: 0,
      providesTags: ['FeatureLock'],
      async queryFn(_arg, api, _extraOptions, baseQuery) {
        const state = api.getState() as RootState;
        return executeFeatureLockStatusQuery({
          url: API_PATHS.PROFILE.FEATURE_LOCK,
          hasToken: Boolean(state.auth?.token),
          signal: api.signal,
          baseQuery,
          onStatusSuccess: (statusData) => {
            api.dispatch(setFeatureLockStatus(statusData));
          },
          onDiagnosticLog: (event) => {
            if (import.meta.env.DEV) {
              console.info('[featureLock]', event);
            }
          },
        });
      },
    }),
    setFeatureLockPin: builder.mutation<FeatureLockStatusResponse, SetFeatureLockPinRequest>({
      query: (body) => ({
        url: API_PATHS.PROFILE.FEATURE_LOCK_PIN,
        method: HTTP_METHODS.POST,
        body,
      }),
      invalidatesTags: ['FeatureLock'],
      async onQueryStarted(_, { dispatch, queryFulfilled }) {
        const { data } = await queryFulfilled;
        if (data?.data) {
          dispatch(setFeatureLockStatus(data.data));
          dispatch(clearAllFeatureGrants());
        }
      },
    }),
    changeFeatureLockPin: builder.mutation<FeatureLockStatusResponse, ChangeFeatureLockPinRequest>({
      query: (body) => ({
        url: API_PATHS.PROFILE.FEATURE_LOCK_PIN,
        method: HTTP_METHODS.PUT,
        body,
      }),
      invalidatesTags: ['FeatureLock'],
      async onQueryStarted(_, { dispatch, queryFulfilled }) {
        const { data } = await queryFulfilled;
        if (data?.data) {
          dispatch(setFeatureLockStatus(data.data));
          dispatch(clearAllFeatureGrants());
        }
      },
    }),
    updateFeatureLockSettings: builder.mutation<
      FeatureLockStatusResponse,
      UpdateFeatureLockSettingsRequest
    >({
      query: (body) => ({
        url: API_PATHS.PROFILE.FEATURE_LOCK_SETTINGS,
        method: HTTP_METHODS.PUT,
        body,
      }),
      invalidatesTags: ['FeatureLock'],
      async onQueryStarted(_, { dispatch, queryFulfilled }) {
        const { data } = await queryFulfilled;
        if (data?.data) {
          dispatch(setFeatureLockStatus(data.data));
          dispatch(clearAllFeatureGrants());
          const lockedTags = collectTagsForFeatures(data.data.effective_locked_features);
          if (lockedTags.length > 0) {
            dispatch(baseApi.util.invalidateTags(lockedTags as never));
          }
        }
      },
    }),
    verifyFeatureLockPin: builder.mutation<VerifyFeatureLockPinResponse, VerifyFeatureLockPinRequest>(
      {
        query: (body) => ({
          url: API_PATHS.PROFILE.FEATURE_LOCK_VERIFY,
          method: HTTP_METHODS.POST,
          body,
        }),
        transformResponse: (
          response: ApiResponse<VerifyFeatureLockPinData>,
          meta: { response?: Response } | undefined
        ): VerifyFeatureLockPinResponse => {
          const token = meta?.response?.headers?.get('x-feature-lock-token') ?? null;
          return {
            ...response,
            token,
          };
        },
        async onQueryStarted({ feature_key }, { dispatch, queryFulfilled }) {
          const { data } = await queryFulfilled;
          if (data?.success && data?.data?.verified && data.token) {
            dispatch(
              grantFeatureUnlock({
                featureKey: feature_key,
                token: data.token,
                allowedFeatures: data.data.allowed_features ?? [feature_key],
                expiresInSeconds: data.data.expires_in ?? 300,
              })
            );
          }
        },
      }
    ),
    revokeFeatureLockToken: builder.mutation<
      ApiResponse<{ revoked: boolean }>,
      { token?: string; revoke_all?: boolean }
    >({
      query: ({ token, revoke_all = false }) => ({
        url: API_PATHS.PROFILE.FEATURE_LOCK_REVOKE,
        method: HTTP_METHODS.POST,
        body: { revoke_all },
        headers: token ? { 'X-Feature-Lock-Token': token } : undefined,
      }),
    }),
  }),
});

export const {
  useGetFeatureLockStatusQuery,
  useSetFeatureLockPinMutation,
  useChangeFeatureLockPinMutation,
  useUpdateFeatureLockSettingsMutation,
  useVerifyFeatureLockPinMutation,
  useRevokeFeatureLockTokenMutation,
} = featureLockApi;
