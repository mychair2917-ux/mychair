import React, { useEffect, useRef } from 'react';
import { useLocation } from 'react-router';

import {
  collectTagsForFeatures,
  getFeatureAncestors,
  isFeatureLockEligibleRole,
  resolveRouteFeatureKey,
} from '../../config/featureLock';
import { ROUTE_PATHS } from '../../constants';
import { useAppDispatch, useAppSelector } from '../../redux/hooks';
import { baseApi } from '../../redux/slices/api/baseApi';
import {
  useGetFeatureLockStatusQuery,
  useRevokeFeatureLockTokenMutation,
} from '../../redux/slices/featureLock/featureLockApi';
import {
  clearExpiredFeatureGrants,
  revokeFeatureGrant,
} from '../../redux/slices/featureLock/featureLockSlice';

function isGrantRelevantToPath(grantKey: string, pathname: string): boolean {
  const clean = pathname.replace(/\/+$/, '');
  const activeRouteKey = resolveRouteFeatureKey(clean);
  if (activeRouteKey && (activeRouteKey === grantKey || getFeatureAncestors(activeRouteKey).includes(grantKey))) {
    return true;
  }

  switch (grantKey) {
    case 'dashboard':
      return clean.endsWith(`/${ROUTE_PATHS.DASHBOARD}`) || clean.endsWith(`/${ROUTE_PATHS.ADMIN_DASHBOARD}`);
    case 'appointments':
      return clean.includes(`/${ROUTE_PATHS.APPOINTMENT_REGISTER}`);
    case 'billing':
      return clean.includes(`/${ROUTE_PATHS.APPOINTMENTS}`) && !clean.includes(`/${ROUTE_PATHS.APPOINTMENT_REGISTER}`);
    case 'billing_finance':
      return clean.includes(`/${ROUTE_PATHS.BILLING_FINANCE}`);
    case 'billing_bills':
      return clean.endsWith(`/${ROUTE_PATHS.BILLING_FINANCE}`) || clean.includes(`/${ROUTE_PATHS.BILLING_FINANCE}/bills`);
    case 'billing_payroll':
      return clean.includes(`/${ROUTE_PATHS.BILLING_FINANCE}/payroll`);
    case 'billing_expenses':
      return clean.includes(`/${ROUTE_PATHS.BILLING_FINANCE}/expenses`);
    case 'my_earnings':
      return clean.includes(`/${ROUTE_PATHS.MY_EARNINGS}`);
    case 'employees':
      return clean.includes(`/${ROUTE_PATHS.SALON_EMPLOYEES}`);
    case 'services':
      return clean.includes(`/${ROUTE_PATHS.SALON_SERVICES}`);
    case 'products_inventory':
    case 'inventory_overview':
    case 'inventory_stocks':
    case 'inventory_purchase':
    case 'inventory_usage':
    case 'inventory_reports':
      return clean.includes(`/${ROUTE_PATHS.PRODUCTS_INVENTORY}`);
    case 'inventory_products':
      return clean.includes(`/${ROUTE_PATHS.PRODUCTS_INVENTORY}`) || clean.includes(`/${ROUTE_PATHS.SALON_SERVICES}`);
    case 'salon_management':
      return (
        clean.includes(`/${ROUTE_PATHS.SALON_EMPLOYEES}`) ||
        clean.includes(`/${ROUTE_PATHS.SALON_SERVICES}`) ||
        clean.includes(`/${ROUTE_PATHS.PRODUCTS_INVENTORY}`)
      );
    case 'customer_analytics':
    case 'customer_analytics_overview':
    case 'customer_analytics_customers':
    case 'customer_analytics_rewards':
      return clean.includes(`/${ROUTE_PATHS.CUSTOMER_ANALYTICS}`);
    case 'customer_analytics_membership':
      return clean.includes(`/${ROUTE_PATHS.CUSTOMER_ANALYTICS}`) || clean.includes(`/${ROUTE_PATHS.SETTINGS}`);
    case 'attendance':
      return clean.includes(`/${ROUTE_PATHS.ATTENDANCE}`);
    case 'leave':
      return clean.includes(`/${ROUTE_PATHS.LEAVE}`);
    case 'invite':
      return (
        clean.includes(`/${ROUTE_PATHS.SALON_INVITE}`) ||
        clean.includes(`/${ROUTE_PATHS.ORG_INVITE}`) ||
        clean.endsWith(`/${ROUTE_PATHS.ADMIN_INVITE}`)
      );
    case 'roles_permissions':
      return clean.includes(`/${ROUTE_PATHS.ROLES_PERMISSIONS}`);
    case 'subscription_management':
      return clean.includes(`/${ROUTE_PATHS.SUBSCRIPTION_MANAGEMENT}`);
    case 'settings':
      return clean.includes(`/${ROUTE_PATHS.SETTINGS}`);
    case 'notifications_communication':
      return clean.includes(`/${ROUTE_PATHS.NOTIFICATIONS_COMMUNICATION}`);
    default:
      return false;
  }
}

const FeatureLockBootstrap: React.FC = () => {
  const dispatch = useAppDispatch();
  const location = useLocation();
  const { token, user } = useAppSelector((state) => state.auth);
  const { activeGrants } = useAppSelector((state) => state.featureLock);

  const isEligible = Boolean(token) && isFeatureLockEligibleRole(user?.role);

  useGetFeatureLockStatusQuery(undefined, {
    skip: !isEligible,
    refetchOnReconnect: true,
  });
  const [revokeRemoteToken] = useRevokeFeatureLockTokenMutation();

  const activeGrantsRef = useRef(activeGrants);
  activeGrantsRef.current = activeGrants;
  const previousPathRef = useRef(location.pathname);

  // Revoke any route-level unlock grants as soon as the user navigates away
  useEffect(() => {
    const prevPath = previousPathRef.current;
    const nextPath = location.pathname;
    if (prevPath === nextPath) return;
    previousPathRef.current = nextPath;

    const currentGrants = Object.values(activeGrantsRef.current);
    if (currentGrants.length === 0) return;

    const toRevoke = currentGrants.filter(
      (grant) => !isGrantRelevantToPath(grant.featureKey, nextPath)
    );

    if (toRevoke.length === 0) return;

    const invalidatedTags = new Set<string>();
    for (const grant of toRevoke) {
      dispatch(revokeFeatureGrant(grant.featureKey));
      revokeRemoteToken({ token: grant.token }).catch(() => undefined);
      collectTagsForFeatures([grant.featureKey]).forEach((tag) => invalidatedTags.add(tag));
    }

    if (invalidatedTags.size > 0) {
      dispatch(baseApi.util.invalidateTags(Array.from(invalidatedTags) as never));
    }
  }, [location.pathname, dispatch, revokeRemoteToken]);

  // Proactively purge grants as soon as their TTL expires
  useEffect(() => {
    const grants = Object.values(activeGrants);
    if (grants.length === 0) return;

    const earliestExpiry = Math.min(...grants.map((g) => g.expiresAt));
    const delayMs = Math.max(250, earliestExpiry - Date.now() + 100);

    const timer = window.setTimeout(() => {
      const now = Date.now();
      const expired = Object.values(activeGrantsRef.current).filter((g) => g.expiresAt <= now);
      dispatch(clearExpiredFeatureGrants());
      const expiredTags = collectTagsForFeatures(expired.map((g) => g.featureKey));
      if (expiredTags.length > 0) {
        dispatch(baseApi.util.invalidateTags(expiredTags as never));
      }
    }, delayMs);

    return () => window.clearTimeout(timer);
  }, [activeGrants, dispatch]);

  return null;
};

export default FeatureLockBootstrap;
