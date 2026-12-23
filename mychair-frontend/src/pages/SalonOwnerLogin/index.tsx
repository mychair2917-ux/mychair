import React from 'react';
import { Form, Formik } from 'formik';
import { useDispatch } from 'react-redux';
import { useLocation, useNavigate } from 'react-router-dom';
import { Button, FormField, Input, PasswordInput } from '../../components/common';
import { showToast } from '../../components/common/Toast/toastService';
import { getApiErrorMessage } from '../../utils/apiErrors';
import { ROUTE_PATHS } from '../../constants';
import { setCredentials } from '../../redux/slices/auth/authSlice';
import { baseApi } from '../../redux/slices/api/baseApi';
import { useSalonOwnerLoginMutation } from '../../redux/slices/salonOwner/salonOwnerApi';
import { SalonOwnerLoginRequest } from '../../redux/slices/salonOwner/Types';
import { SalonOwnerLoginSchema } from '../../validations/InvitationSchema';

import { hashPassword } from '../../utils/crypto';

const SalonOwnerLogin: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const dispatch = useDispatch();
  const [salonOwnerLogin, { isLoading }] = useSalonOwnerLoginMutation();
  const logoutState = location.state as { loggedOut?: boolean; logoutFailed?: boolean } | null;

  const handleSubmit = async (
    values: SalonOwnerLoginRequest,
    { setSubmitting }: { setSubmitting: (v: boolean) => void }
  ) => {
    try {
      const hashedPassword = await hashPassword(values.password);
      const response = await salonOwnerLogin({ ...values, password: hashedPassword }).unwrap();
      if (response.success && response.data) {
        const { access_token, refresh_token, role, salon_id, email, username, id } = response.data;
        // Clear any previous session's RTK Query cache after login succeeds, before storing new credentials
        dispatch(baseApi.util.resetApiState());
        dispatch(
          setCredentials({
            user: {
              id,
              email,
              username: username || undefined,
              full_name: response.data.full_name,
              role,
              first_name: response.data.first_name,
              last_name: response.data.last_name,
              phone: response.data.phone,
              alternate_phone: response.data.alternate_phone,
              avatar: response.data.avatar,
              employee_id: response.data.employee_id,
              employee_code: response.data.employee_code,
              branch_name: response.data.branch_name,
              branch_id: response.data.branch_id,
              salon_name: response.data.salon_name,
              department: response.data.department,
              designation: response.data.designation,
              shift: response.data.shift,
              status: response.data.status,
              joining_date: response.data.joining_date,
              last_login: response.data.last_login,
            },
            token: access_token,
            refreshToken: refresh_token,
            orgId: salon_id,
            permissions: response.data.permissions ?? undefined,
          })
        );
        showToast('success', response.message || 'Login successful');
        navigate(`/orgs/${salon_id}/${ROUTE_PATHS.DASHBOARD}`);
      } else {
        showToast('error', response.message || 'Login failed');
      }
    } catch (err: unknown) {
      showToast('error', getApiErrorMessage(err, 'Invalid email or password'));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-gray-50 p-4 sm:p-6">
      <div className="w-full max-w-md rounded-xl bg-white p-5 sm:p-8 shadow-md">
        <div className="mb-6 flex flex-col items-center">
          <img
            src="/images/logo.png"
            alt="MyChair"
            className="mb-3 h-12 w-12 rounded-xl object-cover"
          />
          <h1 className="text-2xl font-bold text-gray-900">MyChair</h1>
          <p className="mt-1 text-sm text-gray-500">Salon Owner Login</p>
        </div>

        {logoutState?.loggedOut && (
          <div
            className={`mb-4 rounded-xl px-4 py-3 text-sm ${
              logoutState.logoutFailed ? 'bg-amber-50 text-amber-700' : 'bg-blue-50 text-blue-700'
            }`}
          >
            {logoutState.logoutFailed
              ? 'You have been logged out locally. Server session may already be expired.'
              : 'You have been logged out.'}
          </div>
        )}

        <Formik
          initialValues={{ email: '', password: '' }}
          validationSchema={SalonOwnerLoginSchema}
          onSubmit={handleSubmit}
        >
          {({ values, errors, touched, handleChange, handleBlur, isSubmitting }) => (
            <Form className="flex flex-col gap-4">
              <FormField
                label="Email"
                name="email"
                required
                error={errors.email}
                touched={touched.email}
              >
                <Input
                  id="email"
                  name="email"
                  type="email"
                  value={values.email}
                  onChange={handleChange}
                  onBlur={handleBlur}
                  placeholder="Enter email"
                />
              </FormField>
              <FormField
                label="Password"
                name="password"
                required
                error={errors.password}
                touched={touched.password}
              >
                <PasswordInput
                  id="password"
                  name="password"
                  value={values.password}
                  onChange={handleChange}
                  onBlur={handleBlur}
                  placeholder="Enter password"
                  autoComplete="current-password"
                />
              </FormField>
              <Button
                type="submit"
                variant="primary"
                fullWidth
                className="!bg-[var(--color-brand-gold)] hover:!bg-[var(--color-brand-gold-dark)]"
                isLoading={isLoading || isSubmitting}
                loadingText="Signing in..."
              >
                Sign In
              </Button>
            </Form>
          )}
        </Formik>
      </div>
    </div>
  );
};

export default SalonOwnerLogin;
