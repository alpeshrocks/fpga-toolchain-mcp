// Synchronous FIFO with registered read data, full and empty flags and a fill count.
// The memory is written and read in separate clocked blocks so that synthesis
// can map it to block RAM.
`default_nettype none

module sync_fifo #(
    parameter WIDTH      = 8,
    parameter ADDR_WIDTH = 4
) (
    input  wire                  clk,
    input  wire                  rst,
    input  wire                  wr_en,
    input  wire [WIDTH-1:0]      wr_data,
    input  wire                  rd_en,
    output reg  [WIDTH-1:0]      rd_data,
    output wire                  full,
    output wire                  empty,
    output wire [ADDR_WIDTH:0]   count
);
    localparam DEPTH = 1 << ADDR_WIDTH;

    reg [WIDTH-1:0]    mem [0:DEPTH-1];
    reg [ADDR_WIDTH:0] wr_ptr;
    reg [ADDR_WIDTH:0] rd_ptr;

    wire do_write = wr_en && !full;
    wire do_read  = rd_en && !empty;

    assign count = wr_ptr - rd_ptr;
    assign empty = (wr_ptr == rd_ptr);
    assign full  = (count == DEPTH[ADDR_WIDTH:0]);

    always @(posedge clk) begin
        if (do_write) mem[wr_ptr[ADDR_WIDTH-1:0]] <= wr_data;
    end

    always @(posedge clk) begin
        if (do_read) rd_data <= mem[rd_ptr[ADDR_WIDTH-1:0]];
    end

    always @(posedge clk) begin
        if (rst) begin
            wr_ptr <= {(ADDR_WIDTH + 1){1'b0}};
            rd_ptr <= {(ADDR_WIDTH + 1){1'b0}};
        end else begin
            if (do_write) wr_ptr <= wr_ptr + 1'b1;
            if (do_read)  rd_ptr <= rd_ptr + 1'b1;
        end
    end
endmodule

`default_nettype wire
