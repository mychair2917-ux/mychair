import React, { useMemo, useState } from 'react';
import {
  AlertCircle,
  Clock,
  Inbox,
  MessageSquare,
  Phone,
  RefreshCw,
  Send,
  ShieldAlert,
} from 'lucide-react';

import {
  useGetWhatsAppConversationMessagesQuery,
  useGetWhatsAppConversationsQuery,
  useSendSessionWhatsAppMessageMutation,
  type WhatsAppConversationThreadItem,
} from '../../redux/slices/whatsapp/whatsappApi';
import { Button, CommonCard, CommonPagination, Input } from '../common';
import { showToast } from '../common/Toast/toastService';
import { formatDateDMY, formatDateTimeIST } from '../../utils/utilities';

interface WhatsAppInboxPanelProps {
  salonId: string;
  canManage: boolean;
}

export const WhatsAppInboxPanel: React.FC<WhatsAppInboxPanelProps> = ({ salonId, canManage }) => {
  const [threadPage, setThreadPage] = useState(1);
  const [msgPage, setMsgPage] = useState(1);
  const [selectedThreadId, setSelectedThreadId] = useState<string | null>(null);
  const [replyText, setReplyText] = useState('');

  const {
    data: convRes,
    isLoading: isConvLoading,
    isError: isConvError,
    refetch: refetchConvs,
  } = useGetWhatsAppConversationsQuery({ salonId, page: threadPage, limit: 20 });

  const threads = convRes?.data?.items ?? [];
  const totalThreads = convRes?.data?.total ?? 0;

  const selectedThread: WhatsAppConversationThreadItem | null = useMemo(() => {
    if (threads.length === 0) return null;
    if (selectedThreadId) {
      const found = threads.find((t) => t.id === selectedThreadId);
      if (found) return found;
    }
    return threads[0];
  }, [threads, selectedThreadId]);

  const {
    data: convMsgsRes,
    isLoading: isMsgsLoading,
    isError: isMsgsError,
    refetch: refetchConvMsgs,
  } = useGetWhatsAppConversationMessagesQuery(
    {
      conversationId: selectedThread?.id || '',
      salonId,
      page: msgPage,
      limit: 50,
    },
    { skip: !selectedThread?.id }
  );

  const [sendSessionMessage, { isLoading: isSendingReply }] =
    useSendSessionWhatsAppMessageMutation();

  const threadDetails = convMsgsRes?.data?.thread || selectedThread;
  const threadMessages = convMsgsRes?.data?.items ?? [];
  const totalThreadMessages = convMsgsRes?.data?.total ?? 0;

  const isSessionActive = useMemo(() => {
    if (!threadDetails?.session_window_expires_at) return false;
    return new Date(threadDetails.session_window_expires_at).getTime() > Date.now();
  }, [threadDetails]);

  const handleSendReply = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canManage || !threadDetails || !replyText.trim()) return;

    try {
      await sendSessionMessage({
        salon_id: salonId,
        customer_id: threadDetails.customer_id || undefined,
        recipient_phone: threadDetails.customer_phone,
        message_body: replyText.trim(),
      }).unwrap();
      setReplyText('');
      showToast('success', 'Session reply dispatched');
      refetchConvMsgs();
      refetchConvs();
    } catch (err: unknown) {
      const msg =
        (err as { data?: { detail?: string } })?.data?.detail ||
        'Failed to send WhatsApp session reply.';
      showToast('error', msg);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex items-start gap-2.5 rounded-2xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-900">
        <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
        <div>
          <strong>Shared-Number Isolation:</strong> Only conversations confirmed for this salon appear here. Ambiguous shared-number replies that cannot be attributed cleanly are quarantined in the Super Admin review queue.
        </div>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        {/* Left: Conversation Threads */}
        <div className="lg:col-span-5">
          <CommonCard
            title={
              <span className="flex items-center gap-2">
                <Inbox className="h-4 w-4 text-[var(--color-brand-gold-dark)]" />
                Customer Conversations
              </span>
            }
            actions={
              <Button
                variant="secondary"
                size="sm"
                onClick={() => {
                  refetchConvs();
                  if (selectedThread?.id) refetchConvMsgs();
                }}
              >
                <RefreshCw className="h-4 w-4" />
              </Button>
            }
          >
            {isConvLoading ? (
              <div className="py-8 text-center text-sm text-[var(--color-text-secondary)]">
                Loading conversations...
              </div>
            ) : isConvError ? (
              <div className="rounded-xl border border-red-200 bg-red-50 p-3 text-xs text-red-700">
                Unable to load conversation threads.
              </div>
            ) : threads.length === 0 ? (
              <div className="py-8 text-center text-sm text-[var(--color-text-secondary)]">
                No WhatsApp conversations recorded yet for this salon.
              </div>
            ) : (
              <div className="space-y-2.5">
                {threads.map((thread) => {
                  const isSelected = selectedThread?.id === thread.id;
                  const active24h = Boolean(
                    thread.session_window_expires_at &&
                      new Date(thread.session_window_expires_at).getTime() > Date.now()
                  );
                  return (
                    <button
                      key={thread.id}
                      type="button"
                      onClick={() => {
                        setSelectedThreadId(thread.id);
                        setMsgPage(1);
                      }}
                      className={`w-full rounded-2xl border p-3.5 text-left transition ${
                        isSelected
                          ? 'border-[var(--color-brand-gold)] bg-[var(--color-surface-bg)]'
                          : 'border-[var(--color-border-soft)] bg-white hover:bg-[var(--color-surface-bg)]'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div>
                          <div className="text-xs font-semibold text-[var(--color-text-primary)]">
                            {thread.customer_name || thread.customer_phone}
                          </div>
                          {thread.customer_name && (
                            <div className="flex items-center gap-1 font-mono text-[11px] text-[var(--color-text-secondary)]">
                              <Phone className="h-3 w-3 text-[var(--color-brand-gold-dark)]" />
                              {thread.customer_phone}
                            </div>
                          )}
                        </div>
                        <span
                          className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                            active24h
                              ? 'bg-emerald-50 text-emerald-700'
                              : 'bg-slate-100 text-slate-600'
                          }`}
                        >
                          {active24h ? '24h Session Open' : 'Session Closed'}
                        </span>
                      </div>
                      <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--color-text-secondary)]">
                        <span>
                          Mode:{' '}
                          {thread.connection_mode === 'OWN_NUMBER'
                            ? 'Own Number'
                            : 'MyChair Shared'}
                        </span>
                        <span>
                          {thread.last_inbound_at
                            ? `Last reply: ${formatDateDMY(thread.last_inbound_at)}`
                            : thread.last_outbound_at
                              ? `Sent: ${formatDateDMY(thread.last_outbound_at)}`
                              : ''}
                        </span>
                      </div>
                    </button>
                  );
                })}
                {totalThreads > 20 && (
                  <div className="pt-2">
                    <CommonPagination
                      page={threadPage}
                      pageSize={20}
                      totalItems={totalThreads}
                      onPageChange={setThreadPage}
                    />
                  </div>
                )}
              </div>
            )}
          </CommonCard>
        </div>

        {/* Right: Active Thread & Reply Box */}
        <div className="lg:col-span-7">
          <CommonCard
            title={
              threadDetails ? (
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <div className="text-base font-semibold text-[var(--color-text-primary)]">
                      {threadDetails.customer_name || threadDetails.customer_phone}
                    </div>
                    <div className="text-xs font-normal text-[var(--color-text-secondary)]">
                      <span className="font-mono">{threadDetails.customer_phone}</span>
                      {' · '}Salon: {threadDetails.salon_id}
                      {threadDetails.sender_number ? ` · Sender: ${threadDetails.sender_number}` : ''}
                    </div>
                  </div>
                </div>
              ) : (
                'Conversation Details'
              )
            }
          >
            {!selectedThread ? (
              <div className="py-12 text-center text-sm text-[var(--color-text-secondary)]">
                Select a customer conversation on the left to view complete chronological history.
              </div>
            ) : (
              <div className="space-y-4">
                <div className="max-h-96 space-y-3 overflow-y-auto rounded-2xl border border-[var(--color-border-soft)] bg-[var(--color-surface-bg)] p-4">
                  {isMsgsLoading ? (
                    <div className="py-6 text-center text-xs text-[var(--color-text-secondary)]">
                      Loading complete conversation history...
                    </div>
                  ) : isMsgsError ? (
                    <div className="rounded-xl border border-red-200 bg-red-50 p-3 text-xs text-red-700">
                      Unable to load conversation messages. Please retry.
                    </div>
                  ) : threadMessages.length === 0 ? (
                    <div className="flex flex-col items-center justify-center py-8 text-center text-xs text-[var(--color-text-secondary)]">
                      <MessageSquare className="mb-2 h-6 w-6 text-slate-400" />
                      <span>No messages found for this conversation yet.</span>
                    </div>
                  ) : (
                    threadMessages.map((m) => {
                      const isInbound = m.direction === 'INBOUND';
                      return (
                        <div
                          key={m.id}
                          className={`flex ${isInbound ? 'justify-start' : 'justify-end'}`}
                        >
                          <div
                            className={`max-w-[85%] rounded-2xl border px-3.5 py-2.5 text-xs ${
                              isInbound
                                ? 'border-[var(--color-border-soft)] bg-white text-[var(--color-text-primary)]'
                                : 'border-emerald-200 bg-emerald-50 text-emerald-950'
                            }`}
                          >
                            <div className="mb-1 flex items-center justify-between gap-3 text-[10px] font-semibold uppercase tracking-wide opacity-75">
                              <span>
                                {isInbound
                                  ? 'Customer Inbound'
                                  : m.template_name || m.message_type}
                              </span>
                              <span>{m.delivery_status || m.status}</span>
                            </div>
                            <div className="whitespace-pre-wrap text-xs">
                              {m.message_body ||
                                (m.template_name
                                  ? `Template: ${m.template_name}`
                                  : m.message_purpose || m.message_type)}
                            </div>
                            {m.error_message && (
                              <div className="mt-1 text-[11px] text-red-700">
                                Failed: {m.error_message}
                              </div>
                            )}
                            <div className="mt-1 flex items-center gap-1 text-[10px] opacity-70">
                              <Clock className="h-3 w-3" />
                              {m.sent_at || m.created_at
                                ? formatDateTimeIST(m.sent_at || m.created_at)
                                : '-'}
                            </div>
                          </div>
                        </div>
                      );
                    })
                  )}
                </div>

                {totalThreadMessages > 50 && (
                  <CommonPagination
                    page={msgPage}
                    pageSize={50}
                    totalItems={totalThreadMessages}
                    onPageChange={setMsgPage}
                  />
                )}

                {/* Session Reply Composer */}
                <form
                  onSubmit={handleSendReply}
                  className="space-y-2 border-t border-[var(--color-border-soft)] pt-3"
                >
                  {!isSessionActive ? (
                    <div className="flex items-start gap-2 rounded-xl border border-[var(--color-border-soft)] bg-[var(--color-surface-muted)] px-3 py-2 text-xs text-[var(--color-text-secondary)]">
                      <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
                      <span>
                        The 24-hour customer service reply window has expired or no recent customer reply exists. Only pre-approved WhatsApp templates can initiate messages outside an active 24h window.
                      </span>
                    </div>
                  ) : !canManage ? (
                    <div className="text-xs text-[var(--color-text-secondary)]">
                      Read-only mode: only Salon Owner or Salon Admin can send session replies.
                    </div>
                  ) : (
                    <div className="flex flex-col gap-2 sm:flex-row">
                      <Input
                        type="text"
                        autoTitleCase={false}
                        placeholder="Type a WhatsApp reply inside the 24h session window..."
                        value={replyText}
                        onChange={(e) => setReplyText(e.target.value)}
                      />
                      <Button
                        type="submit"
                        size="sm"
                        isLoading={isSendingReply}
                        disabled={!replyText.trim()}
                      >
                        <Send className="h-4 w-4" />
                        Reply
                      </Button>
                    </div>
                  )}
                </form>
              </div>
            )}
          </CommonCard>
        </div>
      </div>
    </div>
  );
};

export default WhatsAppInboxPanel;
