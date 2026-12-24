import React, { useEffect, useState } from 'react';

import { Button, FormField, Input, Select } from '../common';
import WeekOffSelector from '../common/WeekOffSelector';
import Modal from '../common/Modal';
import ModalBody from '../common/Modal/ModalBody';
import ModalFooter from '../common/Modal/ModalFooter';
import ModalHeader from '../common/Modal/ModalHeader';
import { EmployeeListItem } from '../../redux/slices/employees/Types';

interface EmployeeEditModalProps {
  open: boolean;
  employee: EmployeeListItem | null;
  isSubmitting?: boolean;
  onClose: () => void;
  onSubmit: (payload: {
    first_name: string;
    last_name: string;
    email: string;
    phone: string;
    role: string;
    branch_name: string;
    weekly_off: string[];
    shift?: string;
  }) => Promise<void>;
}

const splitName = (fullName: string) => {
  const parts = fullName.trim().split(/\s+/);
  if (parts.length <= 1) return { first: parts[0] ?? '', last: '' };
  return { first: parts[0], last: parts.slice(1).join(' ') };
};

const roleOptions = [
  { value: 'salon_manager', label: 'Manager' },
  { value: 'employee', label: 'Staff' },
];

const ownerRoleOptions = [
  { value: 'salon_owner', label: 'Salon Owner' },
  ...roleOptions,
];

const EmployeeEditModal: React.FC<EmployeeEditModalProps> = ({
  open,
  employee,
  isSubmitting,
  onClose,
  onSubmit,
}) => {
  const [firstName, setFirstName] = useState('');
  const [lastName, setLastName] = useState('');
  const [email, setEmail] = useState('');
  const [phone, setPhone] = useState('');
  const [role, setRole] = useState('employee');
  const [branchName, setBranchName] = useState('');
  const [weeklyOff, setWeeklyOff] = useState<string[]>([]);
  const [shift, setShift] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    if (employee) {
      const { first, last } = splitName(employee.full_name);
      setFirstName(first);
      setLastName(last);
      setEmail(employee.email ?? '');
      setPhone(employee.phone ?? '');
      setRole(employee.role);
      setBranchName(employee.branch_name ?? '');
      setWeeklyOff(employee.weekly_off ?? []);
      setShift(employee.shift ?? '');
      setError('');
    }
  }, [employee]);

  if (!employee) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmedEmail = email.trim();
    if (!trimmedEmail) {
      setError('Email is required');
      return;
    }
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmedEmail)) {
      setError('Enter a valid email address');
      return;
    }
    setError('');
    await onSubmit({
      first_name: firstName,
      last_name: lastName,
      email: trimmedEmail,
      phone,
      role,
      branch_name: branchName,
      weekly_off: weeklyOff,
      shift: shift.trim() || undefined,
    });
  };

  return (
    <Modal open={open} onClose={onClose} size="lg">
      <form onSubmit={handleSubmit}>
        <ModalHeader>Edit employee</ModalHeader>
        <ModalBody className="flex flex-col gap-4">
          <FormField label="First name" name="first_name" required>
            <Input value={firstName} onChange={(e) => setFirstName(e.target.value)} />
          </FormField>
          <FormField label="Last name" name="last_name">
            <Input value={lastName} onChange={(e) => setLastName(e.target.value)} />
          </FormField>
          <FormField label="Email" name="email" required error={error} touched={!!error}>
            <Input
              type="email"
              value={email}
              onChange={(e) => {
                setEmail(e.target.value);
                if (error) setError('');
              }}
              autoComplete="email"
            />
          </FormField>
          <FormField label="Phone" name="phone">
            <Input value={phone} onChange={(e) => setPhone(e.target.value)} />
          </FormField>
          <FormField label="Role" name="role" required>
            <Select
              value={role}
              onChange={(e) => setRole(e.target.value)}
              options={employee.role === 'salon_owner' ? ownerRoleOptions : roleOptions}
              disabled={employee.role === 'salon_owner'}
            />
          </FormField>
          <FormField label="Branch" name="branch_name">
            <Input value={branchName} onChange={(e) => setBranchName(e.target.value)} />
          </FormField>
          <FormField label="Assigned Shift (e.g. 10:00 - 19:00)" name="shift">
            <Input
              value={shift}
              onChange={(e) => setShift(e.target.value)}
              placeholder="10:00 - 19:00 (leave blank to use salon default)"
            />
          </FormField>
          <WeekOffSelector value={weeklyOff} onChange={setWeeklyOff} />
        </ModalBody>
        <ModalFooter>
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button
            type="submit"
            variant="primary"
            className="!bg-[var(--color-brand-gold)] hover:!bg-[var(--color-brand-gold-dark)]"
            isLoading={isSubmitting}
          >
            Save changes
          </Button>
        </ModalFooter>
      </form>
    </Modal>
  );
};

export default EmployeeEditModal;
