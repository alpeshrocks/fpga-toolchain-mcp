// 8N1 UART transmitter. One start bit, eight data bits LSB first, one stop bit.
`default_nettype none

module uart_tx #(
    parameter CLKS_PER_BIT = 16
) (
    input  wire       clk,
    input  wire       rst,
    input  wire       start,
    input  wire [7:0] data,
    output reg        tx,
    output wire       busy
);
    localparam IDLE = 2'd0, START = 2'd1, DATA = 2'd2, STOP = 2'd3;
    localparam DIV_WIDTH = $clog2(CLKS_PER_BIT);
    // Explicit truncation keeps the divider compare width-exact.
    localparam [31:0]          LAST_FULL = CLKS_PER_BIT - 1;
    localparam [DIV_WIDTH-1:0] LAST      = LAST_FULL[DIV_WIDTH-1:0];

    reg [1:0]           state;
    reg [DIV_WIDTH-1:0] div;
    reg [2:0]           bit_index;
    reg [7:0]           shift;

    wire bit_done = (div == LAST);

    assign busy = (state != IDLE);

    always @(posedge clk) begin
        if (rst) begin
            state     <= IDLE;
            tx        <= 1'b1;
            div       <= {DIV_WIDTH{1'b0}};
            bit_index <= 3'd0;
            shift     <= 8'd0;
        end else begin
            case (state)
                IDLE: begin
                    tx  <= 1'b1;
                    div <= {DIV_WIDTH{1'b0}};
                    if (start) begin
                        shift     <= data;
                        bit_index <= 3'd0;
                        tx        <= 1'b0;
                        state     <= START;
                    end
                end
                START: begin
                    if (bit_done) begin
                        div   <= {DIV_WIDTH{1'b0}};
                        tx    <= shift[0];
                        state <= DATA;
                    end else begin
                        div <= div + 1'b1;
                    end
                end
                DATA: begin
                    if (bit_done) begin
                        div <= {DIV_WIDTH{1'b0}};
                        if (bit_index == 3'd7) begin
                            tx    <= 1'b1;
                            state <= STOP;
                        end else begin
                            bit_index <= bit_index + 1'b1;
                            tx        <= shift[bit_index + 3'd1];
                        end
                    end else begin
                        div <= div + 1'b1;
                    end
                end
                default: begin
                    if (bit_done) begin
                        div   <= {DIV_WIDTH{1'b0}};
                        state <= IDLE;
                    end else begin
                        div <= div + 1'b1;
                    end
                end
            endcase
        end
    end
endmodule

`default_nettype wire
